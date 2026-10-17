"""Ma'lumotlar bazasi qatlami: SQLAlchemy 2.0 (async). SQLite yoki PostgreSQL."""
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import (
    BigInteger, Boolean, Date, DateTime, ForeignKey, Integer, String, Text, Time,
    delete, func, select, update,
)
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    """Naive UTC (hamma datetime ustunlar shu formatda)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def next_occurrence(repeat: str, weekday: int | None, start: date) -> date:
    """Takroriy reja uchun `start` sanasidan boshlab keyingi mos sana."""
    if repeat == "weekly":
        wd = start.weekday() if weekday is None else weekday
        return start + timedelta(days=(wd - start.weekday()) % 7)
    return start  # daily


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)  # Telegram ID
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    first_name: Mapped[str | None] = mapped_column(String(128), nullable=True)

    summary: Mapped[str] = mapped_column(Text, default="")
    summarized_upto_id: Mapped[int] = mapped_column(Integer, default=0)

    is_blocked: Mapped[bool] = mapped_column(Boolean, default=False)
    proactive_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    unanswered_proactive: Mapped[int] = mapped_column(Integer, default=0)

    # Shaxsiy sozlamalar (None = standart)
    morning_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)  # kun boshidan daqiqada
    quiet_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quiet_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hour_counts: Mapped[str] = mapped_column(Text, default="")  # 24 ta son, vergul bilan

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_active_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_proactive_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_followup_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # UTC
    last_morning_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_evening_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_weekly_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    usage_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    usage_count: Mapped[int] = mapped_column(Integer, default=0)


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(16))  # "user" | "assistant"
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Item(Base):
    """Reja / voqea / vazifa / odat."""
    __tablename__ = "items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(300))
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    repeat: Mapped[str | None] = mapped_column(String(16), nullable=True)   # daily | weekly
    repeat_weekday: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="open")         # open | done | dropped
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_asked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    snooze_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    remind_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # UTC; aniq vaqtli eslatma
    ask_count: Mapped[int] = mapped_column(Integer, default=0)


class Completion(Base):
    """Bajarilganlar jurnali (hafta xulosasi uchun; takroriy odatlar ham shu yerda hisoblanadi)."""
    __tablename__ = "completions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(300))
    completed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AllowedUser(Base):
    """Admin ruxsat bergan foydalanuvchilar (/allow)."""
    __tablename__ = "allowed_users"

    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    added_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Database:
    def __init__(self, url: str):
        self.url = url
        self.engine = create_async_engine(url, echo=False)
        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False)

    async def init(self) -> None:
        async with self.engine.begin() as conn:
            if self.url.startswith("sqlite"):
                await conn.exec_driver_sql("PRAGMA journal_mode=WAL")
                await conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            await conn.run_sync(Base.metadata.create_all)
            await self._migrate(conn)

    async def _migrate(self, conn) -> None:
        """create_all mavjud jadvalga yangi ustun qo'shmaydi — shuning uchun qo'lda (ma'lumot yo'qolmaydi)."""
        if self.url.startswith("sqlite"):
            res = await conn.exec_driver_sql("PRAGMA table_info(items)")
            cols = {row[1] for row in res.fetchall()}
            if "remind_at" not in cols:
                await conn.exec_driver_sql("ALTER TABLE items ADD COLUMN remind_at DATETIME")
        else:
            await conn.exec_driver_sql("ALTER TABLE items ADD COLUMN IF NOT EXISTS remind_at TIMESTAMP")

    async def close(self) -> None:
        await self.engine.dispose()

    # ---------- Users ----------
    async def upsert_user(self, tg_id: int, username: str | None, first_name: str | None) -> User:
        """Foydalanuvchi faolligi: yangilaydi, blokni olib tashlaydi, javobsiz hisobni nolga tushiradi."""
        async with self.session_factory() as s:
            user = await s.get(User, tg_id)
            if user is None:
                user = User(id=tg_id)
                s.add(user)
            user.username = username
            user.first_name = first_name
            user.is_blocked = False
            user.last_active_at = utcnow()
            user.unanswered_proactive = 0
            await s.commit()
            await s.refresh(user)
            return user

    async def get_user(self, user_id: int) -> User | None:
        async with self.session_factory() as s:
            return await s.get(User, user_id)

    async def update_user(self, user_id: int, **values) -> None:
        async with self.session_factory() as s:
            await s.execute(update(User).where(User.id == user_id).values(**values))
            await s.commit()

    async def set_blocked(self, user_id: int, blocked: bool = True) -> None:
        await self.update_user(user_id, is_blocked=blocked)

    async def schedule_next_followup(self, user_id: int, when: datetime) -> None:
        await self.update_user(user_id, next_followup_at=when)

    async def mark_morning_sent(self, user_id: int, d: date) -> None:
        await self.update_user(user_id, last_morning_date=d, last_proactive_at=utcnow())

    async def mark_evening_sent(self, user_id: int, d: date) -> None:
        await self.update_user(user_id, last_evening_date=d, last_proactive_at=utcnow())

    async def mark_weekly_sent(self, user_id: int, d: date) -> None:
        await self.update_user(user_id, last_weekly_date=d, last_proactive_at=utcnow())

    async def mark_followup_sent(self, user_id: int) -> None:
        await self.update_user(
            user_id,
            last_proactive_at=utcnow(),
            unanswered_proactive=User.unanswered_proactive + 1,
        )

    async def get_proactive_users(self) -> list[User]:
        stmt = select(User).where(User.is_blocked.is_(False), User.proactive_enabled.is_(True))
        async with self.session_factory() as s:
            return list((await s.execute(stmt)).scalars().all())

    async def record_activity(self, user_id: int, local_hour: int) -> None:
        """Foydalanuvchi qaysi soatlarda yozishini hisoblaydi (moslashuvchan follow-up uchun)."""
        async with self.session_factory() as s:
            user = await s.get(User, user_id)
            if user is None:
                return
            try:
                counts = [int(x) for x in user.hour_counts.split(",")]
            except ValueError:
                counts = []
            if len(counts) != 24:
                counts = [0] * 24
            counts[local_hour] += 1
            if sum(counts) > 400:  # eski ma'lumotlar ta'sirini kamaytirish
                counts = [c // 2 for c in counts]
            user.hour_counts = ",".join(map(str, counts))
            await s.commit()

    async def bump_usage(self, user_id: int, today: date) -> int:
        async with self.session_factory() as s:
            user = await s.get(User, user_id)
            if user is None:
                return 0
            if user.usage_date != today:
                user.usage_date, user.usage_count = today, 0
            user.usage_count += 1
            await s.commit()
            return user.usage_count

    async def get_stats(self, since: datetime) -> dict:
        async with self.session_factory() as s:
            async def count(stmt):
                return (await s.execute(stmt)).scalar_one()

            return {
                "users": await count(select(func.count()).select_from(User)),
                "active_24h": await count(
                    select(func.count()).select_from(User).where(User.last_active_at >= since)
                ),
                "blocked": await count(
                    select(func.count()).select_from(User).where(User.is_blocked.is_(True))
                ),
                "open_items": await count(
                    select(func.count()).select_from(Item).where(Item.status == "open")
                ),
                "messages": await count(select(func.count()).select_from(Message)),
            }

    # ---------- Messages ----------
    async def add_message(self, user_id: int, role: str, content: str) -> int:
        async with self.session_factory() as s:
            msg = Message(user_id=user_id, role=role, content=content)
            s.add(msg)
            await s.commit()
            return msg.id

    async def get_recent_messages(self, user_id: int, n: int) -> list[Message]:
        stmt = select(Message).where(Message.user_id == user_id).order_by(Message.id.desc()).limit(n)
        async with self.session_factory() as s:
            rows = list((await s.execute(stmt)).scalars().all())
        return rows[::-1]

    async def get_unsummarized(self, user_id: int) -> list[Message]:
        stmt = (
            select(Message)
            .join(User, User.id == Message.user_id)
            .where(Message.user_id == user_id, Message.id > User.summarized_upto_id)
            .order_by(Message.id)
        )
        async with self.session_factory() as s:
            return list((await s.execute(stmt)).scalars().all())

    async def set_summary(self, user_id: int, summary: str, upto_id: int) -> None:
        await self.update_user(user_id, summary=summary, summarized_upto_id=upto_id)

    async def clear_history(self, user_id: int) -> None:
        async with self.session_factory() as s:
            await s.execute(delete(Message).where(Message.user_id == user_id))
            await s.execute(delete(Item).where(Item.user_id == user_id))
            await s.execute(delete(Completion).where(Completion.user_id == user_id))
            await s.execute(
                update(User).where(User.id == user_id).values(summary="", summarized_upto_id=0)
            )
            await s.commit()

    # ---------- Items ----------
    async def add_items(self, user_id: int, items: list[dict]) -> None:
        async with self.session_factory() as s:
            for it in items:
                s.add(Item(user_id=user_id, **it))
            await s.commit()

    async def get_item(self, user_id: int, item_id: int) -> Item | None:
        async with self.session_factory() as s:
            it = await s.get(Item, item_id)
            return it if it and it.user_id == user_id else None

    async def get_open_items(self, user_id: int) -> list[Item]:
        stmt = (
            select(Item)
            .where(Item.user_id == user_id, Item.status == "open")
            .order_by(Item.due_date.is_(None), Item.due_date, Item.id)
        )
        async with self.session_factory() as s:
            return list((await s.execute(stmt)).scalars().all())

    async def set_item_status(self, user_id: int, ids: list[int], status: str) -> int:
        if not ids:
            return 0
        async with self.session_factory() as s:
            res = await s.execute(
                update(Item)
                .where(Item.user_id == user_id, Item.id.in_(ids), Item.status == "open")
                .values(status=status)
            )
            await s.commit()
            return res.rowcount or 0

    async def complete_items(self, user_id: int, ids: list[int], today: date) -> list[str]:
        """Bajarildi deb belgilaydi. Takroriy reja yopilmaydi — keyingi sanaga o'tadi."""
        if not ids:
            return []
        titles: list[str] = []
        async with self.session_factory() as s:
            rows = (
                await s.execute(
                    select(Item).where(Item.user_id == user_id, Item.id.in_(ids), Item.status == "open")
                )
            ).scalars().all()
            for it in rows:
                s.add(Completion(user_id=user_id, title=it.title))
                titles.append(it.title)
                if it.repeat:
                    it.due_date = next_occurrence(it.repeat, it.repeat_weekday, today + timedelta(days=1))
                    it.ask_count, it.last_asked_at, it.snooze_until = 0, None, None
                else:
                    it.status = "done"
            await s.commit()
        return titles

    async def snooze_item(self, user_id: int, item_id: int, until: datetime) -> None:
        async with self.session_factory() as s:
            await s.execute(
                update(Item)
                .where(Item.user_id == user_id, Item.id == item_id, Item.status == "open")
                .values(snooze_until=until)
            )
            await s.commit()

    async def roll_recurring(self, today: date) -> None:
        """Muddati o'tib ketgan takroriy rejalarni keyingi mos sanaga suradi."""
        async with self.session_factory() as s:
            rows = (
                await s.execute(
                    select(Item).where(Item.status == "open", Item.repeat.is_not(None))
                )
            ).scalars().all()
            changed = False
            for it in rows:
                if it.due_date is None or it.due_date < today:
                    it.due_date = next_occurrence(it.repeat, it.repeat_weekday, today)
                    it.ask_count, it.last_asked_at, it.snooze_until = 0, None, None
                    changed = True
            if changed:
                await s.commit()

    async def mark_items_asked(self, ids: list[int], today: date, max_asks: int) -> None:
        if not ids:
            return
        async with self.session_factory() as s:
            await s.execute(
                update(Item)
                .where(Item.id.in_(ids))
                .values(ask_count=Item.ask_count + 1, last_asked_at=utcnow())
            )
            # Takroriy bo'lmagan, muddati o'tgan va bir necha marta javobsiz qolgan reja yopiladi
            await s.execute(
                update(Item)
                .where(
                    Item.id.in_(ids),
                    Item.repeat.is_(None),
                    Item.ask_count >= max_asks,
                    Item.due_date.is_not(None),
                    Item.due_date < today,
                )
                .values(status="dropped")
            )
            await s.commit()

    async def get_completions_since(self, user_id: int, since: datetime) -> list[Completion]:
        stmt = select(Completion).where(Completion.user_id == user_id, Completion.completed_at >= since)
        async with self.session_factory() as s:
            return list((await s.execute(stmt)).scalars().all())

    # ---------- Ruxsat ro'yxati ----------
    async def allow_user(self, user_id: int, added_by: int | None, name: str | None = None) -> bool:
        """True — yangi qo'shildi, False — oldindan bor edi."""
        async with self.session_factory() as s:
            existing = await s.get(AllowedUser, user_id)
            if existing:
                if name:
                    existing.name = name
                    await s.commit()
                return False
            s.add(AllowedUser(user_id=user_id, added_by=added_by, name=name))
            await s.commit()
            return True

    async def deny_user(self, user_id: int) -> bool:
        async with self.session_factory() as s:
            res = await s.execute(delete(AllowedUser).where(AllowedUser.user_id == user_id))
            await s.commit()
            return (res.rowcount or 0) > 0

    async def list_allowed(self) -> list[AllowedUser]:
        async with self.session_factory() as s:
            return list((await s.execute(select(AllowedUser).order_by(AllowedUser.added_at))).scalars().all())

    async def allowed_ids(self) -> set[int]:
        return {a.user_id for a in await self.list_allowed()}

    # ---------- Aniq vaqtli eslatmalar ----------
    async def get_due_reminders(self, now: datetime) -> list[Item]:
        stmt = select(Item).where(
            Item.status == "open", Item.remind_at.is_not(None), Item.remind_at <= now
        )
        async with self.session_factory() as s:
            return list((await s.execute(stmt)).scalars().all())

    async def finish_reminder(self, item_id: int) -> None:
        """Eslatma yuborildi. Muddatsiz sof eslatma yopiladi; muddati bor reja ochiq qoladi."""
        async with self.session_factory() as s:
            it = await s.get(Item, item_id)
            if it is None:
                return
            it.remind_at = None
            if it.due_date is None and not it.repeat:
                it.status = "done"
            await s.commit()
