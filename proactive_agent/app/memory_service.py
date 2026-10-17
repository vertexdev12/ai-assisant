"""Foydalanuvchi xotirasi: kontekst yig'ish + Summary Memory."""
import asyncio
import logging
from collections import defaultdict

from app.config import Settings
from app.database import Database
from app.llm_service import LLMError, LLMService

log = logging.getLogger(__name__)


class MemoryService:
    def __init__(self, db: Database, llm: LLMService, s: Settings):
        self.db, self.llm, self.s = db, llm, s
        self._locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def build_context(self, user_id: int) -> list[dict]:
        user = await self.db.get_user(user_id)
        system = self.s.system_prompt
        if user and user.summary:
            system += f"\n\nFoydalanuvchi bilan oldingi suhbatlar xulosasi:\n{user.summary}"
        history = await self.db.get_unsummarized(user_id)
        messages = [{"role": "system", "content": system}]
        messages += [
            {"role": m.role, "content": m.content[: self.s.max_message_chars]} for m in history
        ]
        return messages

    async def maybe_summarize(self, user_id: int) -> None:
        async with self._locks[user_id]:
            pending = await self.db.get_unsummarized(user_id)
            if len(pending) <= self.s.summarize_threshold:
                return
            to_fold = pending[: -self.s.keep_recent]
            user = await self.db.get_user(user_id)
            try:
                new_summary = await self.llm.summarize(user.summary if user else "", to_fold)
            except LLMError as e:
                log.warning("Xulosalash bajarilmadi (user=%s): %s", user_id, e)
                return
            await self.db.set_summary(user_id, new_summary, to_fold[-1].id)
            log.info("User %s: %d ta xabar xulosalandi", user_id, len(to_fold))
