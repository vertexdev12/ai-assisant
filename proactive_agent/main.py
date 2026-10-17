import asyncio
import logging
import os

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand, BotCommandScopeChat

from app.access import AccessControl
from app.bot import router
from app.config import settings
from app.database import Database
from app.llm_service import LLMService
from app.memory_service import MemoryService
from app.planner import Planner
from app.scheduler import ProactiveScheduler
from app.weather import WeatherService

COMMANDS = [
    BotCommand(command="plans", description="Eslab qolingan rejalarim"),
    BotCommand(command="weather", description="Bugungi ob-havo"),
    BotCommand(command="done", description="Rejani bajarildi deb belgilash"),
    BotCommand(command="time", description="Ertalabki xabar vaqti"),
    BotCommand(command="quiet", description="Jim soatlar"),
    BotCommand(command="settings", description="Sozlamalar"),
    BotCommand(command="proactive", description="Birinchi yozishni yoqish/o'chirish"),
    BotCommand(command="reset", description="Hammasini tozalash"),
    BotCommand(command="myid", description="Telegram ID'im"),
]

ADMIN_COMMANDS = COMMANDS + [
    BotCommand(command="allow", description="Foydalanuvchiga ruxsat berish"),
    BotCommand(command="deny", description="Ruxsatni olib tashlash"),
    BotCommand(command="users", description="Ruxsat berilganlar ro'yxati"),
    BotCommand(command="stats", description="Statistika"),
    BotCommand(command="llmtest", description="Gemini ulanishini tekshirish"),
    BotCommand(command="backup", description="Zaxira nusxa yuklab olish"),
    BotCommand(command="morningtest", description="Ertalabki xabarni hoziroq sinash"),
]


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    os.makedirs("data", exist_ok=True)

    db = Database(settings.database_url)
    await db.init()

    llm = LLMService(settings)
    await llm.ping()  # faqat ogohlantirish chiqaradi

    access = AccessControl(db, settings)
    await access.refresh()
    if settings.private_mode and not settings.admin_set:
        logging.warning("PRIVATE_MODE yoqilgan, lekin ADMIN_IDS bo'sh — hech kim botdan foydalana olmaydi!")

    memory = MemoryService(db, llm, settings)
    planner = Planner(db, llm, settings)
    weather = WeatherService(settings)
    bot = Bot(settings.bot_token)
    await bot.set_my_commands(COMMANDS)
    for admin_id in settings.admin_set:
        try:
            await bot.set_my_commands(ADMIN_COMMANDS, scope=BotCommandScopeChat(chat_id=admin_id))
        except Exception as e:  # noqa: BLE001
            logging.warning("Admin (%s) menyusini o'rnatib bo'lmadi: %s", admin_id, e)

    dp = Dispatcher(db=db, llm=llm, memory=memory, planner=planner, access=access, weather=weather)
    dp.include_router(router)

    scheduler = ProactiveScheduler(bot, db, llm, memory, planner, access, weather, settings)
    dp["scheduler"] = scheduler
    scheduler.start()

    try:
        await dp.start_polling(bot)
    finally:
        scheduler.shutdown()
        await bot.session.close()
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
