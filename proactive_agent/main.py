import asyncio
import logging
import os

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand

from app.bot import router
from app.config import settings
from app.database import Database
from app.llm_service import LLMService
from app.memory_service import MemoryService
from app.planner import Planner
from app.scheduler import ProactiveScheduler

COMMANDS = [
    BotCommand(command="plans", description="Eslab qolingan rejalarim"),
    BotCommand(command="done", description="Rejani bajarildi deb belgilash"),
    BotCommand(command="time", description="Ertalabki xabar vaqti"),
    BotCommand(command="quiet", description="Jim soatlar"),
    BotCommand(command="settings", description="Sozlamalar"),
    BotCommand(command="proactive", description="Birinchi yozishni yoqish/o'chirish"),
    BotCommand(command="reset", description="Hammasini tozalash"),
    BotCommand(command="myid", description="Telegram ID'im"),
]


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    os.makedirs("data", exist_ok=True)

    db = Database(settings.database_url)
    await db.init()

    llm = LLMService(settings)
    await llm.ping()  # faqat ogohlantirish chiqaradi

    memory = MemoryService(db, llm, settings)
    planner = Planner(db, llm, settings)
    bot = Bot(settings.bot_token)
    await bot.set_my_commands(COMMANDS)

    dp = Dispatcher(db=db, llm=llm, memory=memory, planner=planner)
    dp.include_router(router)

    scheduler = ProactiveScheduler(bot, db, llm, memory, planner, settings)
    scheduler.start()

    try:
        await dp.start_polling(bot)
    finally:
        scheduler.shutdown()
        await bot.session.close()
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
