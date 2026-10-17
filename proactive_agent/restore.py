"""Zaxirani tiklash:  python restore.py backup_20261017_0400.json.gz [--force]

DATABASE_URL (.env yoki muhit o'zgaruvchisi) ko'rsatgan bazaga yuklaydi.
Railway Postgres uchun:  railway run python restore.py backup.json.gz
"""
import asyncio
import sys

from app.backup import import_backup
from app.config import settings
from app.database import Database


async def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        print(__doc__)
        return
    force = "--force" in sys.argv
    with open(args[0], "rb") as f:
        raw = f.read()
    db = Database(settings.database_url)
    await db.init()
    try:
        counts = await import_backup(db, raw, force=force)
        print("Tiklandi:", counts)
    except RuntimeError as e:
        print("Xato:", e)
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
