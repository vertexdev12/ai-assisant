"""Rejalar: xabardan ajratish, tanlash, vaqt qoidalari va moslashuvchan follow-up."""
import logging
import random
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from app.config import Settings
from app.database import Database, Item, User, next_occurrence, utcnow
from app.llm_service import LLMError, LLMService

log = logging.getLogger(__name__)

REPEAT_LABELS = {"daily": "har kuni", "weekly": "har hafta"}


def _parse_date(v: str | None) -> date | None:
    try:
        return date.fromisoformat(v) if v else None
    except ValueError:
        return None


def _parse_time(v: str | None) -> time | None:
    try:
        return time.fromisoformat(v) if v else None
    except ValueError:
        return None


def parse_counts(raw: str | None) -> list[int]:
    try:
        counts = [int(x) for x in (raw or "").split(",")]
    except ValueError:
        return [0] * 24
    return counts if len(counts) == 24 else [0] * 24


class Planner:
    def __init__(self, db: Database, llm: LLMService, s: Settings):
        self.db, self.llm, self.s = db, llm, s
        self.tz = ZoneInfo(s.timezone)

    # ---------- Vaqt ----------
    def now_local(self) -> datetime:
        return datetime.now(self.tz)

    def today(self) -> date:
        return self.now_local().date()

    def now_str(self) -> str:
        return self.now_local().strftime("%Y-%m-%d %H:%M, %A")

    def morning_minutes(self, user: User) -> int:
        if user.morning_minutes is not None:
            return user.morning_minutes
        return self.s.morning_hour * 60 + self.s.morning_minute

    def quiet_hours(self, user: User | None) -> tuple[int, int]:
        qs = user.quiet_start if user and user.quiet_start is not None else self.s.quiet_start_hour
        qe = user.quiet_end if user and user.quiet_end is not None else self.s.quiet_end_hour
        return qs, qe

    def is_quiet(self, user: User | None, hour: int) -> bool:
        qs, qe = self.quiet_hours(user)
        return (hour >= qs or hour < qe) if qs > qe else (qs <= hour < qe)

    def next_followup_time(self, user: User | None) -> datetime:
        """2-3 soat oralig'ida vaqt tanlaydi; foydalanuvchi odatda faol soatlarni afzal ko'radi."""
        counts = parse_counts(user.hour_counts if user else "")
        peak = max(counts) or 1
        lo, hi = int(self.s.followup_min_hours * 60), int(self.s.followup_max_hours * 60)
        now = utcnow()
        cands, weights = [], []
        for off in range(lo, hi + 1, 10):
            t = now + timedelta(minutes=off)
            local_hour = t.replace(tzinfo=timezone.utc).astimezone(self.tz).hour
            w = 0.0 if self.is_quiet(user, local_hour) else 1 + 4 * counts[local_hour] / peak
            cands.append(t)
            weights.append(w)
        if sum(weights) == 0:
            weights = [1.0] * len(cands)
        return random.choices(cands, weights)[0] + timedelta(seconds=random.randint(0, 540))

    async def reschedule(self, user_id: int) -> None:
        user = await self.db.get_user(user_id)
        await self.db.schedule_next_followup(user_id, self.next_followup_time(user))

    # ---------- Ko'rsatish ----------
    @staticmethod
    def format_due(item: Item, today: date) -> str:
        if item.due_date is None:
            label = "muddatsiz"
        else:
            delta = (item.due_date - today).days
            if delta == 0:
                label = "bugun"
            elif delta == 1:
                label = "ertaga"
            elif delta == -1:
                label = "kecha (muddati o'tgan)"
            elif delta < 0:
                label = f"{-delta} kun oldin (muddati o'tgan)"
            else:
                label = item.due_date.strftime("%d.%m.%Y")
            if item.due_time:
                label += f" {item.due_time:%H:%M}"
        if item.repeat:
            label += f" [{REPEAT_LABELS.get(item.repeat, item.repeat)}]"
        return label

    def describe_items(self, items: list[Item]) -> str:
        today = self.today()
        return "\n".join(f"- {i.title} — {self.format_due(i, today)}" for i in items)

    # ---------- Tanlash ----------
    def pick_focus_items(self, items: list[Item], morning: bool = False) -> list[Item]:
        today = self.today()
        now = utcnow()
        min_gap = timedelta(hours=self.s.item_min_gap_hours)
        scored = []
        for it in items:
            if it.snooze_until and it.snooze_until > now:
                continue
            if not morning and it.last_asked_at and now - it.last_asked_at < min_gap:
                continue
            if it.due_date is None:
                if morning or it.ask_count >= 2:
                    continue
                bucket = 3
            else:
                d = (it.due_date - today).days
                if d < 0:
                    bucket = 0   # muddati o'tgan
                elif d == 0:
                    bucket = 1   # bugun
                elif d == 1:
                    bucket = 2   # ertaga
                else:
                    continue
            scored.append((bucket, it.ask_count, it.due_date or date.max, it))
        scored.sort(key=lambda x: x[:3])
        return [x[3] for x in scored[: (5 if morning else 2)]]

    # ---------- Ajratish ----------
    def _parse_remind(self, ni) -> datetime | None:
        now = utcnow()
        if ni.remind_in_minutes and 0 < ni.remind_in_minutes <= 60 * 24 * 60:
            return now + timedelta(minutes=int(ni.remind_in_minutes))
        if ni.remind_at:
            try:
                local = datetime.strptime(ni.remind_at.strip()[:16], "%Y-%m-%d %H:%M").replace(tzinfo=self.tz)
            except ValueError:
                return None
            t_utc = local.astimezone(timezone.utc).replace(tzinfo=None)
            return t_utc if t_utc > now else None
        return None

    async def process_message(self, user_id: int, text: str) -> list[tuple[str, datetime]]:
        """Fon rejimida: yangi rejalarni ajratadi, bajarilganlarini yopadi.
        Yaratilgan vaqtli eslatmalarni qaytaradi: [(nom, remind_at_utc)]."""
        if len(text.strip()) < 4:
            return []
        try:
            recent = await self.db.get_recent_messages(user_id, 4)
            last_assistant = next((m.content for m in reversed(recent) if m.role == "assistant"), None)
            open_items = await self.db.get_open_items(user_id)
            result = await self.llm.extract_items(text, last_assistant, open_items, self.now_str())

            today = self.today()
            valid = {i.id for i in open_items}
            done = [i for i in result.completed_ids if i in valid]
            dropped = [i for i in result.dropped_ids if i in valid]
            await self.db.complete_items(user_id, done, today)
            await self.db.set_item_status(user_id, dropped, "dropped")

            existing = {i.title.strip().lower() for i in open_items}
            new, reminders = [], []
            for ni in result.new_items:
                title = ni.title.strip()[:300]
                remind_at = self._parse_remind(ni)
                if not title or (title.lower() in existing and remind_at is None):
                    continue
                existing.add(title.lower())
                due = _parse_date(ni.due)
                repeat = ni.repeat if ni.repeat in REPEAT_LABELS else None
                weekday = ni.weekday if ni.weekday is not None and 0 <= ni.weekday <= 6 else None
                if repeat == "weekly" and weekday is None and due:
                    weekday = due.weekday()
                if repeat and (due is None or due < today):
                    due = next_occurrence(repeat, weekday, today)
                new.append({
                    "title": title, "due_date": due, "due_time": _parse_time(ni.due_time),
                    "repeat": repeat, "repeat_weekday": weekday, "remind_at": remind_at,
                })
                if remind_at:
                    reminders.append((title, remind_at))
            await self.db.add_items(user_id, new)
            if new or done or dropped:
                log.info("User %s: +%d reja (%d eslatma), %d bajarildi, %d bekor",
                         user_id, len(new), len(reminders), len(done), len(dropped))
            return reminders
        except LLMError as e:
            log.warning("Reja ajratilmadi (user=%s): %s", user_id, e)
        except Exception:  # noqa: BLE001
            log.exception("Reja ajratishda kutilmagan xato (user=%s)", user_id)
        return []
