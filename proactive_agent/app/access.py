"""Kirish nazorati: adminlar, .env ro'yxati va admin /allow bilan bergan ruxsatlar (bazada)."""
import logging
import time

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.types import User as TgUser

from app.config import Settings
from app.database import Database

log = logging.getLogger(__name__)

REQUEST_COOLDOWN = 3600  # bitta foydalanuvchi adminga soatiga 1 martadan ko'p so'rov yubormaydi


class AccessControl:
    def __init__(self, db: Database, s: Settings):
        self.db, self.s = db, s
        self._db_ids: set[int] = set()
        self._last_request: dict[int, float] = {}

    async def refresh(self) -> None:
        self._db_ids = await self.db.allowed_ids()

    def is_admin(self, uid: int) -> bool:
        return uid in self.s.admin_set

    def is_allowed(self, uid: int) -> bool:
        if not self.s.private_mode:
            return True
        return uid in self.s.admin_set or uid in self.s.allowed_set or uid in self._db_ids

    async def allow(self, uid: int, by: int, name: str | None = None) -> bool:
        new = await self.db.allow_user(uid, by, name)
        await self.refresh()
        return new

    async def deny(self, uid: int) -> bool:
        removed = await self.db.deny_user(uid)
        await self.refresh()
        return removed

    async def request_access(self, bot: Bot, user: TgUser) -> bool:
        """Adminlarga tugmali so'rov yuboradi. True — so'rov yuborilgan (yoki yaqinda yuborilgan)."""
        if not self.s.admin_set:
            return False
        now = time.monotonic()
        last = self._last_request.get(user.id)
        if last is not None and now - last < REQUEST_COOLDOWN:
            return True
        text = (
            "🔔 Botga kirish so'rovi\n"
            f"Ism: {user.full_name}\n"
            f"Username: {'@' + user.username if user.username else '—'}\n"
            f"ID: {user.id}"
        )
        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Ruxsat berish", callback_data=f"a:ok:{user.id}"),
            InlineKeyboardButton(text="❌ Rad etish", callback_data=f"a:no:{user.id}"),
        ]])
        delivered = False
        for admin_id in self.s.admin_set:
            try:
                await bot.send_message(admin_id, text, reply_markup=markup)
                delivered = True
            except TelegramAPIError as e:
                log.warning("Adminga (%s) so'rov yuborib bo'lmadi: %s", admin_id, e)
        if delivered:
            self._last_request[user.id] = now
        return delivered
