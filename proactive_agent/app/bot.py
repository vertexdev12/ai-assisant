"""Telegram handlerlar (aiogram 3). Handlerlar yupqa: mantiq service'larda."""
import asyncio
import io
import logging
import re
from collections import defaultdict
from datetime import timedelta, timezone

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from app.access import AccessControl
from app.backup import MAX_TELEGRAM_BYTES, make_backup_file
from app.config import settings
from app.database import Database, utcnow
from app.keyboards import strip_item_rows
from app.llm_service import LLMError, LLMService
from app.memory_service import MemoryService
from app.planner import Planner
from app.weather import WeatherService

log = logging.getLogger(__name__)
router = Router()

_user_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
_bg_tasks: set[asyncio.Task] = set()


def spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


# ---------- Kirish nazorati (yopiq rejim) ----------
class AccessMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        access: AccessControl = data["access"]
        user = getattr(event, "from_user", None)
        if user is None or access.is_allowed(user.id):
            return await handler(event, data)
        if isinstance(event, Message):
            if (event.text or "").startswith("/myid"):
                return await handler(event, data)
            sent = await access.request_access(data["bot"], user)
            await event.answer(
                "Bu bot yopiq (private). "
                + ("So'rovingiz adminga yuborildi, ruxsat berilsa xabar beraman ✅"
                   if sent else "Kirish uchun /myid yozib, ID'ingizni adminga yuboring.")
            )
        elif isinstance(event, CallbackQuery):
            await event.answer("Ruxsat yo'q", show_alert=True)
        return None


router.message.outer_middleware(AccessMiddleware())
router.callback_query.outer_middleware(AccessMiddleware())


# ---------- Yordamchilar ----------
async def _typing_loop(bot: Bot, chat_id: int) -> None:
    while True:
        try:
            await bot.send_chat_action(chat_id, ChatAction.TYPING)
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(4)


def split_text(text: str, limit: int = 4000) -> list[str]:
    chunks = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        chunks.append(text)
    return chunks


async def check_limit(message: Message, db: Database, planner: Planner) -> bool:
    n = await db.bump_usage(message.from_user.id, planner.today())
    if n > settings.daily_message_limit:
        await message.answer("Bugungi xabarlar limiti tugadi (bepul kvotani tejash uchun). Ertaga davom etamiz 🙂")
        return False
    return True


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


# ---------- Buyruqlar ----------
@router.message(CommandStart())
async def cmd_start(message: Message, db: Database, planner: Planner) -> None:
    u = message.from_user
    await db.upsert_user(u.id, u.username, u.first_name)
    await planner.reschedule(u.id)
    await message.answer(
        f"Salom, {u.first_name}! 👋 Men sening shaxsiy AI yordamchingman.\n\n"
        "Matn, ovozli xabar yoki rasm yubor. Rejalaringni (imtihon, laboratoriya, uchrashuv, "
        "«har kuni 5 km yugurish») ayt — eslab qolaman, ertalab va kun davomida o'zim so'rab turaman.\n\n"
        "/plans — eslab qolgan rejalar\n"
        "/done <raqam> — bajarilgan deb belgilash\n"
        "/time 07:30 — ertalabki xabar vaqti\n"
        "/quiet 22-08 — jim soatlar\n"
        "/settings — sozlamalar\n"
        "/proactive on|off — men birinchi yozishimni yoqish/o'chirish\n"
        "/reset — hamma narsani tozalash\n\n"
        "ℹ️ Suhbatlar javob tayyorlash uchun Google Gemini xizmatiga yuboriladi, "
        "bot egasi ma'lumotlar bazasini ko'ra oladi."
    )


@router.message(Command("myid"))
async def cmd_myid(message: Message) -> None:
    await message.answer(f"Sening Telegram ID'ing: {message.from_user.id}")


@router.message(Command("reset"))
async def cmd_reset(message: Message, db: Database) -> None:
    await db.clear_history(message.from_user.id)
    await message.answer("Suhbat tarixi, xulosa va rejalar tozalandi ✅")


@router.message(Command("proactive"))
async def cmd_proactive(message: Message, command: CommandObject, db: Database, planner: Planner) -> None:
    arg = (command.args or "").strip().lower()
    if arg not in {"on", "off"}:
        await message.answer("Foydalanish: /proactive on  yoki  /proactive off")
        return
    u = message.from_user
    await db.upsert_user(u.id, u.username, u.first_name)
    await db.update_user(u.id, proactive_enabled=(arg == "on"))
    if arg == "on":
        await planner.reschedule(u.id)
    await message.answer("Proactive rejim yoqildi ✅" if arg == "on" else "Proactive rejim o'chirildi 🔕")


@router.message(Command("time"))
async def cmd_time(message: Message, command: CommandObject, db: Database, planner: Planner) -> None:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", (command.args or "").strip())
    if not m or not (4 <= int(m[1]) <= 15 and int(m[2]) < 60):
        await message.answer("Foydalanish: /time 07:30  (04:00 dan 15:59 gacha)")
        return
    u = message.from_user
    await db.upsert_user(u.id, u.username, u.first_name)
    minutes = int(m[1]) * 60 + int(m[2])
    await db.update_user(u.id, morning_minutes=minutes)
    await message.answer(f"Ertalabki xabar endi har kuni {_hhmm(minutes)} da keladi ⏰")


@router.message(Command("quiet"))
async def cmd_quiet(message: Message, command: CommandObject, db: Database) -> None:
    arg = (command.args or "").strip().lower()
    u = message.from_user
    await db.upsert_user(u.id, u.username, u.first_name)
    if arg in {"off", "default", "reset"}:
        await db.update_user(u.id, quiet_start=None, quiet_end=None)
        await message.answer(
            f"Jim soatlar standartga qaytdi ({settings.quiet_start_hour:02d}:00–{settings.quiet_end_hour:02d}:00)."
        )
        return
    m = re.fullmatch(r"(\d{1,2})\s*[-–]\s*(\d{1,2})", arg)
    if not m or int(m[1]) > 23 or int(m[2]) > 23 or m[1] == m[2]:
        await message.answer("Foydalanish: /quiet 22-08  (shu oraliqda yozmayman). Standartga: /quiet off")
        return
    await db.update_user(u.id, quiet_start=int(m[1]), quiet_end=int(m[2]))
    await message.answer(f"Jim soatlar: {int(m[1]):02d}:00–{int(m[2]):02d}:00 🌙 (bu vaqtda o'zim yozmayman)")


@router.message(Command("settings"))
async def cmd_settings(message: Message, db: Database, planner: Planner) -> None:
    u = message.from_user
    user = await db.upsert_user(u.id, u.username, u.first_name)
    qs, qe = planner.quiet_hours(user)
    await message.answer(
        "⚙️ Sozlamalar\n"
        f"• Ertalabki xabar: {_hhmm(planner.morning_minutes(user))}  (/time)\n"
        f"• Jim soatlar: {qs:02d}:00–{qe:02d}:00  (/quiet)\n"
        f"• Proactive rejim: {'yoqilgan' if user.proactive_enabled else 'o`chirilgan'}  (/proactive)\n"
        f"• Bugungi xabarlar: {user.usage_count if user.usage_date == planner.today() else 0}/{settings.daily_message_limit}"
    )


@router.message(Command("plans"))
async def cmd_plans(message: Message, db: Database, planner: Planner) -> None:
    items = await db.get_open_items(message.from_user.id)
    if not items:
        await message.answer("Hozircha ochiq rejalar yo'q. Menga ayt — o'zim eslab qolaman 🙂")
        return
    today = planner.today()
    def _remind(i) -> str:
        if not i.remind_at:
            return ""
        local = i.remind_at.replace(tzinfo=timezone.utc).astimezone(planner.tz)
        return f"  ⏰ {local:%d.%m %H:%M}"

    lines = [f"{i.id}. {i.title} — {planner.format_due(i, today)}{_remind(i)}" for i in items]
    await message.answer("📋 Ochiq rejalaring:\n" + "\n".join(lines) + "\n\nBajarilganini belgilash: /done <raqam>")


@router.message(Command("done"))
async def cmd_done(message: Message, command: CommandObject, db: Database, planner: Planner) -> None:
    arg = (command.args or "").strip()
    if not arg.isdigit():
        await message.answer("Foydalanish: /done 3  (raqamni /plans dan oling)")
        return
    titles = await db.complete_items(message.from_user.id, [int(arg)], planner.today())
    await message.answer("Barakalla! ✅" if titles else "Bunday ochiq reja topilmadi.")


@router.message(Command("stats"))
async def cmd_stats(message: Message, db: Database, llm: LLMService) -> None:
    if message.from_user.id not in settings.admin_set:
        return
    st = await db.get_stats(utcnow() - timedelta(hours=24))
    await message.answer(
        "📊 Statistika\n"
        f"Foydalanuvchilar: {st['users']} (24 soatda faol: {st['active_24h']}, bloklagan: {st['blocked']})\n"
        f"Ochiq rejalar: {st['open_items']}\nXabarlar (bazada): {st['messages']}\n"
        f"Gemini (ishga tushgandan beri): {llm.stats['calls']} so'rov, "
        f"{llm.stats['rate_limited']} marta 429, {llm.stats['errors']} xato"
    )


# ---------- Admin: ruxsat boshqaruvi ----------
async def _notify_user(bot: Bot, uid: int, text: str) -> bool:
    try:
        await bot.send_message(uid, text)
        return True
    except TelegramAPIError:
        return False  # foydalanuvchi hali botni ochmagan bo'lishi mumkin


def _parse_id(args: str | None) -> tuple[int | None, str | None]:
    parts = (args or "").split(maxsplit=1)
    if not parts or not parts[0].lstrip("-").isdigit():
        return None, None
    return int(parts[0]), (parts[1].strip()[:100] if len(parts) > 1 else None)


@router.message(Command("allow"))
async def cmd_allow(message: Message, command: CommandObject, bot: Bot, access: AccessControl) -> None:
    if not access.is_admin(message.from_user.id):
        return
    uid, name = _parse_id(command.args)
    if uid is None:
        await message.answer("Foydalanish: /allow <ID> [ism]\nMasalan: /allow 123456789 Aziz\n"
                             "ID ni foydalanuvchi botga /myid yozib bilib oladi.")
        return
    new = await access.allow(uid, message.from_user.id, name)
    if not new:
        await message.answer(f"{uid} allaqachon ruxsatlar ro'yxatida.")
        return
    sent = await _notify_user(bot, uid, "Sizga botdan foydalanishga ruxsat berildi 🎉 /start ni bosing.")
    await message.answer(
        f"✅ {uid} ga ruxsat berildi."
        + ("" if sent else "\nUnga xabar yuborib bo'lmadi — o'zi botni ochib /start bosishi kerak.")
    )


@router.message(Command("deny"))
async def cmd_deny(message: Message, command: CommandObject, access: AccessControl) -> None:
    if not access.is_admin(message.from_user.id):
        return
    uid, _ = _parse_id(command.args)
    if uid is None:
        await message.answer("Foydalanish: /deny <ID>")
        return
    if access.is_admin(uid):
        await message.answer("Adminning ruxsatini olib bo'lmaydi (ADMIN_IDS dan o'chiring).")
        return
    removed = await access.deny(uid)
    text = (f"🚫 {uid} ning ruxsati olib tashlandi. Bot unga endi javob bermaydi va o'zi ham yozmaydi."
            if removed else "Bu ID /allow bilan qo'shilganlar ro'yxatida yo'q.")
    if uid in settings.allowed_set:
        text += "\n⚠️ U .env dagi ALLOWED_USER_IDS ro'yxatida ham — u yerdan o'chirmasangiz, ruxsat qoladi."
    await message.answer(text)


@router.message(Command("users"))
async def cmd_users(message: Message, db: Database, access: AccessControl) -> None:
    if not access.is_admin(message.from_user.id):
        return

    async def line(icon: str, uid: int, name: str | None) -> str:
        user = await db.get_user(uid)
        label = name or (user.first_name if user and user.first_name else "—")
        if user is None:
            seen = "hali /start bosmagan"
        else:
            days = (utcnow() - user.last_active_at).days
            seen = "bugun faol" if days == 0 else f"{days} kun oldin faol"
        return f"{icon} {uid} — {label} ({seen})"

    lines = [await line("👑", uid, None) for uid in sorted(settings.admin_set)]
    lines += [await line("📄", uid, None) for uid in sorted(settings.allowed_set - settings.admin_set)]
    for a in await db.list_allowed():
        lines.append(await line("✅", a.user_id, a.name))
    mode = "yopiq (private)" if settings.private_mode else "ochiq (hamma kira oladi)"
    await message.answer(
        f"👥 Ruxsatlar — rejim: {mode}\n" + ("\n".join(lines) or "Ro'yxat bo'sh")
        + "\n\n/allow <ID> — ruxsat berish\n/deny <ID> — olib tashlash"
    )


@router.callback_query(F.data.startswith("a:"))
async def on_access_button(cb: CallbackQuery, bot: Bot, access: AccessControl) -> None:
    if not access.is_admin(cb.from_user.id):
        await cb.answer("Faqat admin uchun", show_alert=True)
        return
    try:
        _, action, sid = cb.data.split(":")
        uid = int(sid)
    except ValueError:
        await cb.answer()
        return
    if action == "ok":
        await access.allow(uid, cb.from_user.id)
        sent = await _notify_user(bot, uid, "Sizga botdan foydalanishga ruxsat berildi 🎉 /start ni bosing.")
        await cb.answer("Ruxsat berildi ✅")
        verdict = "✅ Ruxsat berildi" + ("" if sent else " (foydalanuvchiga xabar yuborib bo'lmadi)")
    else:
        await cb.answer("Rad etildi")
        verdict = "❌ Rad etildi"
    try:
        await cb.message.edit_text(f"{cb.message.text}\n\n{verdict} — {cb.from_user.first_name}", reply_markup=None)
    except TelegramBadRequest:
        pass


@router.message(Command("backup"))
async def cmd_backup(message: Message, db: Database, access: AccessControl) -> None:
    if not access.is_admin(message.from_user.id):
        return
    name, raw = await make_backup_file(db)
    if len(raw) > MAX_TELEGRAM_BYTES:
        await message.answer("Zaxira Telegram limiti (50 MB) dan katta. Railway Postgres'dan to'g'ridan-to'g'ri nusxa oling.")
        return
    await message.answer_document(
        BufferedInputFile(raw, filename=name),
        caption=f"💾 Zaxira nusxa ({len(raw) // 1024} KB)\nTiklash: python restore.py {name}",
    )


@router.message(Command("weather"))
async def cmd_weather(message: Message, weather: WeatherService) -> None:
    text = await weather.get_summary()
    if not text:
        await message.answer("Hozir ob-havo ma'lumotini ola olmadim 😔 Birozdan keyin qayta urinib ko'r.")
        return
    await message.answer(f"🌤 {settings.weather_city} ob-havosi\n{text}")


@router.message(Command("morningtest"))
async def cmd_morningtest(message: Message, db: Database, planner: Planner, access: AccessControl, scheduler) -> None:
    if not access.is_admin(message.from_user.id):
        return
    u = message.from_user
    user = await db.upsert_user(u.id, u.username, u.first_name)
    await message.answer("Ertalabki xabar sinovi (haqiqiy jadvalga ta'sir qilmaydi)…")
    await scheduler._send(user, "morning", planner.today(), test=True)


@router.message(Command("llmtest"))
async def cmd_llmtest(message: Message, llm: LLMService, access: AccessControl) -> None:
    if not access.is_admin(message.from_user.id):
        return
    await message.answer("Gemini ulanishini tekshiryapman…")
    await message.answer((await llm.diagnose())[:4000])


# ---------- Inline tugmalar ----------
@router.callback_query(F.data.startswith("i:"))
async def on_item_button(cb: CallbackQuery, db: Database, planner: Planner) -> None:
    try:
        _, action, sid = cb.data.split(":")
        item_id = int(sid)
    except ValueError:
        await cb.answer()
        return
    u = cb.from_user
    await db.upsert_user(u.id, u.username, u.first_name)
    await db.record_activity(u.id, planner.now_local().hour)

    item = await db.get_item(u.id, item_id)
    if item is None or item.status != "open":
        await cb.answer("Bu reja allaqachon yopilgan", show_alert=False)
        note = None
    elif action == "d":
        await db.complete_items(u.id, [item_id], planner.today())
        await cb.answer("Barakalla! ✅")
        note = f"(✅ «{item.title}» ni bajardim)"
    elif action == "s":
        await db.snooze_item(u.id, item_id, utcnow() + timedelta(hours=settings.snooze_hours))
        await cb.answer("Keyinroq eslataman ⏰")
        note = f"(⏰ «{item.title}» ni keyinroq eslatishni so'radim)"
    else:
        await db.set_item_status(u.id, [item_id], "dropped")
        await cb.answer("Bekor qilindi ❌")
        note = f"(❌ «{item.title}» endi kerak emas)"

    if note:
        await db.add_message(u.id, "user", note)
    await planner.reschedule(u.id)
    try:
        await cb.message.edit_reply_markup(reply_markup=strip_item_rows(cb.message.reply_markup, item_id))
    except TelegramBadRequest:
        pass


# ---------- Asosiy suhbat ----------
async def _extract_and_confirm(message: Message, user_id: int, text: str, planner: Planner) -> None:
    reminders = await planner.process_message(user_id, text)
    for title, when_utc in reminders:
        local = when_utc.replace(tzinfo=timezone.utc).astimezone(planner.tz)
        mins = max(1, int((when_utc - utcnow()).total_seconds() // 60))
        when = local.strftime("%H:%M") if mins < 24 * 60 else local.strftime("%d.%m %H:%M")
        rel = f" ({mins} daqiqadan keyin)" if mins < 120 else ""
        try:
            await message.answer(f"⏰ Eslatma o'rnatildi: «{title}» — {when} da{rel}")
        except Exception:  # noqa: BLE001
            pass


async def handle_user_text(
    message: Message, text: str, user, bot: Bot, db: Database, llm: LLMService,
    memory: MemoryService, planner: Planner,
) -> None:
    await db.record_activity(user.id, planner.now_local().hour)

    async with _user_locks[user.id]:
        await db.add_message(user.id, "user", text)
        spawn(_extract_and_confirm(message, user.id, text, planner))  # rejalarni ajratish — fon rejimida

        typing = asyncio.create_task(_typing_loop(bot, message.chat.id))
        try:
            context = await memory.build_context(user.id)
            answer = await llm.reply(context)
        except LLMError as e:
            log.warning("Javob yaratilmadi (user=%s): %s", user.id, e)
            await message.answer("Hozir javob bera olmayapman 😔 Birozdan keyin qayta urinib ko'r.")
            return
        finally:
            typing.cancel()

        await db.add_message(user.id, "assistant", answer)
        for chunk in split_text(answer):
            await message.answer(chunk)

    await planner.reschedule(user.id)  # keyingi follow-up: shu suhbatdan 2-3 soat keyin
    spawn(memory.maybe_summarize(user.id))


@router.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message, bot: Bot, db: Database, llm: LLMService,
                  memory: MemoryService, planner: Planner) -> None:
    u = message.from_user
    user = await db.upsert_user(u.id, u.username, u.first_name)
    if not await check_limit(message, db, planner):
        return
    await handle_user_text(message, message.text, user, bot, db, llm, memory, planner)


@router.message(F.voice)
async def on_voice(message: Message, bot: Bot, db: Database, llm: LLMService,
                   memory: MemoryService, planner: Planner) -> None:
    u, v = message.from_user, message.voice
    if (v.duration or 0) > settings.max_voice_seconds or (v.file_size or 0) > settings.max_file_mb * 1024 * 1024:
        await message.answer(f"Ovozli xabar juda uzun. {settings.max_voice_seconds} soniyagacha yubor 🙏")
        return
    user = await db.upsert_user(u.id, u.username, u.first_name)
    if not await check_limit(message, db, planner):
        return
    typing = asyncio.create_task(_typing_loop(bot, message.chat.id))
    try:
        buf = io.BytesIO()
        await bot.download(v, destination=buf)
        text = await llm.transcribe(buf.getvalue(), v.mime_type or "audio/ogg")
    except Exception as e:  # noqa: BLE001
        log.warning("Ovozni o'qib bo'lmadi (user=%s): %s", u.id, e)
        await message.answer("Ovozli xabarni tushuna olmadim 😔 Qayta yuborib ko'r yoki yozib yubor.")
        return
    finally:
        typing.cancel()
    await message.answer(f"🎤 {text}")
    await handle_user_text(message, text, user, bot, db, llm, memory, planner)


@router.message(F.photo)
async def on_photo(message: Message, bot: Bot, db: Database, llm: LLMService,
                   memory: MemoryService, planner: Planner) -> None:
    u, photo = message.from_user, message.photo[-1]
    if (photo.file_size or 0) > settings.max_file_mb * 1024 * 1024:
        await message.answer("Rasm juda katta 🙏 Kichikroq yubor.")
        return
    user = await db.upsert_user(u.id, u.username, u.first_name)
    if not await check_limit(message, db, planner):
        return
    typing = asyncio.create_task(_typing_loop(bot, message.chat.id))
    try:
        buf = io.BytesIO()
        await bot.download(photo, destination=buf)
        desc = await llm.describe_image(buf.getvalue(), "image/jpeg", message.caption)
    except Exception as e:  # noqa: BLE001
        log.warning("Rasmni o'qib bo'lmadi (user=%s): %s", u.id, e)
        await message.answer("Rasmni ko'ra olmadim 😔 Qayta yuborib ko'r.")
        return
    finally:
        typing.cancel()
    caption = f" {message.caption}" if message.caption else ""
    text = f"[Rasm yubordim]{caption}\n[Rasm tavsifi: {desc}]"
    await handle_user_text(message, text, user, bot, db, llm, memory, planner)
