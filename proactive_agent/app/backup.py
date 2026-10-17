"""Zaxira nusxa: barcha ma'lumotlarni JSON (gzip) ko'rinishida eksport/import qilish.
SQLite va PostgreSQL uchun bir xil ishlaydi."""
import gzip
import json
from datetime import date, datetime, time

from sqlalchemy import delete, select, text

from app.database import AllowedUser, Completion, Database, Item, Message, User, utcnow

# Tartib muhim: avval users (boshqalar unga bog'langan)
TABLES = [User, Message, Item, Completion, AllowedUser]
MAX_TELEGRAM_BYTES = 49 * 1024 * 1024


def _ser(v):
    if isinstance(v, datetime):  # datetime — date'ning ichki turi, shuning uchun birinchi tekshiriladi
        return v.isoformat()
    if isinstance(v, (date, time)):
        return v.isoformat()
    return v


def _deser(column, v):
    if v is None:
        return None
    t = column.type.python_type
    if t is datetime:
        return datetime.fromisoformat(v)
    if t is date:
        return date.fromisoformat(v)
    if t is time:
        return time.fromisoformat(v)
    return v


async def export_backup(db: Database) -> bytes:
    data = {"version": 1, "created_at": utcnow().isoformat(), "tables": {}}
    async with db.session_factory() as s:
        for model in TABLES:
            rows = (await s.execute(select(model))).scalars().all()
            data["tables"][model.__tablename__] = [
                {c.name: _ser(getattr(r, c.name)) for c in model.__table__.columns} for r in rows
            ]
    return gzip.compress(json.dumps(data, ensure_ascii=False).encode("utf-8"))


async def make_backup_file(db: Database) -> tuple[str, bytes]:
    raw = await export_backup(db)
    return f"backup_{utcnow():%Y%m%d_%H%M}.json.gz", raw


async def import_backup(db: Database, raw: bytes, force: bool = False) -> dict[str, int]:
    """Zaxirani bazaga tiklaydi. Baza bo'sh bo'lmasa, force=True bo'lmaguncha rad etadi."""
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    data = json.loads(raw.decode("utf-8"))
    if data.get("version") != 1:
        raise RuntimeError("Noma'lum zaxira formati")

    counts: dict[str, int] = {}
    async with db.session_factory() as s:
        has_users = (await s.execute(select(User.id).limit(1))).first() is not None
        if has_users and not force:
            raise RuntimeError("Baza bo'sh emas. Ustiga yozish uchun --force qo'shing (mavjud ma'lumotlar o'chadi!).")
        if force:
            for model in reversed(TABLES):
                await s.execute(delete(model))
        for model in TABLES:
            rows = data["tables"].get(model.__tablename__, [])
            for row in rows:
                s.add(model(**{c.name: _deser(c, row.get(c.name)) for c in model.__table__.columns}))
            await s.flush()  # keyingi jadvalga o'tishdan oldin yozib qo'yamiz (tashqi kalitlar tartibi)
            counts[model.__tablename__] = len(rows)
        await s.commit()

        if not db.url.startswith("sqlite"):
            # PostgreSQL: aniq id bilan kiritilgandan keyin ketma-ketliklarni yangilash
            for tbl in ("messages", "items", "completions"):
                await s.execute(text(
                    f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), COALESCE((SELECT MAX(id) FROM {tbl}), 1))"
                ))
            await s.commit()
    return counts
