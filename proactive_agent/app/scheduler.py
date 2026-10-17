"""Proactive rejim (har tick = tick_minutes daqiqa). Holat bazada — restart/deploy xavfsiz.

Ustuvorlik: ertalabki xabar > hafta xulosasi > oldingi kuni kechqurun eslatma > 2-3 soatlik follow-up.
Har bir foydalanuvchi uchun shaxsiy ertalab vaqti (/time) va jim soatlar (/quiet) hisobga olinadi.
"""
import asyncio
import logging
from collections import Counter
from datetime import date, datetime, timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import BufferedInputFile, InlineKeyboardMarkup
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.access import AccessControl
from app.backup import MAX_TELEGRAM_BYTES, make_backup_file
from app.config import Settings
from app.database import Database, Item, User, utcnow
from app.keyboards import item_keyboard
from app.llm_service import LLMError, LLMService
from app.memory_service import MemoryService
from app.planner import Planner
from app.weather import WeatherService

log = logging.getLogger(__name__)


class ProactiveScheduler:
    def __init__(self, bot: Bot, db: Database, llm: LLMService, memory: MemoryService,
                 planner: Planner, access: AccessControl, weather: WeatherService, s: Settings):
        self.bot, self.db, self.llm, self.memory, self.planner, self.s = bot, db, llm, memory, planner, s
        self.access = access
        self.weather = weather
        self.scheduler = AsyncIOScheduler(timezone=planner.tz)

    def start(self) -> None:
        self.scheduler.add_job(
            self.tick,
            IntervalTrigger(minutes=self.s.tick_minutes),
            id="proactive_tick",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=60,
        )
        self.scheduler.add_job(
            self.reminder_tick,
            IntervalTrigger(seconds=60),
            id="reminder_tick",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=60,
        )
        mode = self.s.auto_backup.strip().lower()
        if mode in ("daily", "weekly"):
            trigger = (CronTrigger(hour=4, minute=0) if mode == "daily"
                       else CronTrigger(day_of_week="sun", hour=4, minute=0))
            self.scheduler.add_job(self.backup_job, trigger, id="auto_backup", max_instances=1, misfire_grace_time=3600)
        self.scheduler.start()
        log.info("Scheduler ishga tushdi (tick: %d daqiqa, eslatmalar: har 1 daqiqada)", self.s.tick_minutes)

    def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    async def tick(self) -> None:
        now_local = self.planner.now_local()
        await self.db.roll_recurring(now_local.date())
        for user in await self.db.get_proactive_users():
            if not self.access.is_allowed(user.id):  # ruxsati olib tashlanganlarga yozmaymiz
                continue
            try:
                await self._process(user, now_local)
            except Exception:  # noqa: BLE001 — bitta user butun tsiklni to'xtatmasligi kerak
                log.exception("Proactive: kutilmagan xato (user=%s)", user.id)
            await asyncio.sleep(1.0)  # Telegram flood limitidan saqlanish

    async def backup_job(self) -> None:
        """Avtomatik zaxira nusxa: adminlarga Telegram orqali (fayl sifatida)."""
        name, raw = await make_backup_file(self.db)
        if len(raw) > MAX_TELEGRAM_BYTES:
            log.warning("Zaxira Telegram limitidan katta (%d bayt) — yuborilmadi", len(raw))
            return
        for admin_id in self.s.admin_set:
            try:
                await self.bot.send_document(
                    admin_id, BufferedInputFile(raw, filename=name),
                    caption=f"💾 Avtomatik zaxira ({len(raw) // 1024} KB)",
                )
            except TelegramAPIError as e:
                log.warning("Zaxirani adminga (%s) yuborib bo'lmadi: %s", admin_id, e)

    async def reminder_tick(self) -> None:
        """Foydalanuvchi so'ragan aniq vaqtli eslatmalar (jim soatlarga qaramaydi — o'zi so'ragan)."""
        for it in await self.db.get_due_reminders(utcnow()):
            try:
                await self._send_reminder(it)
            except Exception:  # noqa: BLE001
                log.exception("Eslatma yuborishda xato (item=%s)", it.id)

    async def _send_reminder(self, it: Item) -> None:
        user = await self.db.get_user(it.user_id)
        if user is None or user.is_blocked or not self.access.is_allowed(user.id):
            await self.db.finish_reminder(it.id)
            return
        text = f"⏰ Eslatma: {it.title}"  # LLM ishlamasa ham eslatma yetib boradi
        try:
            context = await self.memory.build_context(user.id)
            text = await self.llm.proactive_message(
                user.first_name, context, "reminder", it.title, self.planner.now_str()
            )
        except LLMError as e:
            log.warning("Eslatma matni LLM'siz yuboriladi (user=%s): %s", user.id, e)
        keeps_open = it.due_date is not None or it.repeat is not None
        if await self._deliver(user, text, item_keyboard([it]) if keeps_open else None):
            await self.db.add_message(user.id, "assistant", text)
            await self.db.finish_reminder(it.id)

    @staticmethod
    def _in_window(now_min: int, start_min: int, hours: int) -> bool:
        return start_min <= now_min < start_min + hours * 60

    async def _process(self, user: User, now_local: datetime) -> None:
        s, today = self.s, now_local.date()
        hour = now_local.hour
        now_min = hour * 60 + now_local.minute
        if self.planner.is_quiet(user, hour):
            return

        if user.last_morning_date != today and self._in_window(
            now_min, self.planner.morning_minutes(user), s.morning_window_hours
        ):
            await self._send(user, "morning", today)
        elif (
            today.weekday() == s.weekly_weekday
            and user.last_weekly_date != today
            and self._in_window(now_min, s.weekly_hour * 60, s.weekly_window_hours)
        ):
            await self._send(user, "weekly", today)
        elif (
            user.last_evening_date != today
            and user.last_weekly_date != today
            and self._in_window(now_min, s.evening_hour * 60, s.evening_window_hours)
        ):
            await self._send(user, "evening", today)
        elif user.next_followup_at is None:
            await self.planner.reschedule(user.id)
        elif (
            user.next_followup_at <= utcnow()
            and user.unanswered_proactive < s.proactive_max_unanswered
        ):
            await self._send(user, "followup", today)

    async def _mark(self, user: User, kind: str, today: date) -> None:
        if kind == "morning":
            await self.db.mark_morning_sent(user.id, today)
        elif kind == "evening":
            await self.db.mark_evening_sent(user.id, today)
        elif kind == "weekly":
            await self.db.mark_weekly_sent(user.id, today)
        else:
            await self.db.mark_followup_sent(user.id)

    async def _weekly_text(self, user: User, items, today: date) -> str:
        done = await self.db.get_completions_since(user.id, utcnow() - timedelta(days=7))
        counts = Counter(c.title for c in done)
        done_txt = "\n".join(f"- {t}" + (f" ×{n}" if n > 1 else "") for t, n in counts.items()) or "- (yo'q)"
        upcoming = [i for i in items if i.due_date and (i.due_date - today).days <= 7]
        up_txt = self.planner.describe_items(upcoming) or "- (yo'q)"
        return f"BAJARILGANLAR (so'nggi 7 kun):\n{done_txt}\n\nOCHIQ VA KELASI 7 KUNDAGI REJALAR:\n{up_txt}"

    async def _send(self, user: User, kind: str, today: date, test: bool = False) -> None:
        """test=True: yuboradi, lekin jadval/hisoblagichlarga tegmaydi (admin sinovi uchun)."""
        context = await self.memory.build_context(user.id)
        if len(context) <= 1 and not test:
            # Hali hech qanday suhbat yo'q — yozadigan narsa yo'q
            if kind == "followup":
                await self.planner.reschedule(user.id)
            else:
                await self._mark(user, kind, today)
            return

        items = await self.db.get_open_items(user.id)
        focus: list = []
        if kind in ("morning", "followup"):
            focus = self.planner.pick_focus_items(items, morning=(kind == "morning"))
            info = self.planner.describe_items(focus)
        elif kind == "evening":
            focus = [i for i in items if i.due_date == today + timedelta(days=1)][:3]
            if not focus:  # ertaga hech narsa yo'q — yozmaymiz
                await self._mark(user, kind, today)
                return
            info = self.planner.describe_items(focus)
        else:  # weekly
            info = await self._weekly_text(user, items, today)

        if kind == "morning":
            forecast = await self.weather.get_summary()
            if forecast:
                plans = info or "(muddatli reja yo'q)"
                info = f"BUGUNGI REJALAR:\n{plans}\n\nOB-HAVO ({self.s.weather_city}):\n{forecast}"

        try:
            text = await self.llm.proactive_message(
                user.first_name, context, kind, info, self.planner.now_str()
            )
        except LLMError as e:
            log.warning("Proactive[%s]: LLM xatosi (user=%s): %s", kind, user.id, e)
            return  # keyingi tickda qayta uriniladi

        markup = item_keyboard(focus) if kind != "weekly" else None
        if not await self._deliver(user, text, markup):
            return
        if test:
            return

        await self.db.add_message(user.id, "assistant", text)
        await self._mark(user, kind, today)
        await self.planner.reschedule(user.id)
        if focus:
            await self.db.mark_items_asked([i.id for i in focus], today, self.s.item_max_asks)

    async def _deliver(self, user: User, text: str, markup: InlineKeyboardMarkup | None) -> bool:
        for attempt in range(2):
            try:
                await self.bot.send_message(user.id, text, reply_markup=markup)
                return True
            except TelegramRetryAfter as e:
                if attempt == 0:
                    await asyncio.sleep(e.retry_after + 1)
                    continue
                return False
            except TelegramForbiddenError:
                await self.db.set_blocked(user.id, True)
                log.info("User %s botni bloklagan — o'chirib qo'yildi", user.id)
                return False
            except TelegramBadRequest as e:
                await self.db.set_blocked(user.id, True)
                log.info("User %s ga yuborib bo'lmadi: %s", user.id, e)
                return False
            except TelegramAPIError as e:
                log.warning("Telegram xatosi (user=%s): %s", user.id, e)
                return False
        return False
