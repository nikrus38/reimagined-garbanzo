"""Точка входа. Запуск: python -m bot.main (или docker compose up)."""
import asyncio
import logging
import os
import sys

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand

from .catalog.loader import load_catalog
from .catalog.store import CatalogStore
from .config import get_settings
from .db import models as db_models  # noqa: F401 - регистрация ORM-таблиц
from .db.base import Base, make_engine, make_pool
from .handlers import ROUTERS
from .middlewares.auth import OwnerOnlyMiddleware
from .middlewares.db import DbSessionMiddleware
from .providers.registry import build_providers

COMMANDS: list[tuple[str, str]] = [
    ("start", "Статус бота"),
    ("new", "Новый диалог (очистить память)"),
    ("model", "Выбрать модель"),
    ("models", "Каталог моделей"),
    ("settings", "Настройки вкл/выкл"),
    ("system", "Системный промпт"),
    ("temp", "Температура"),
    ("tokens", "Максимум токенов ответа"),
    ("budget", "Месячный лимит трат, $"),
    ("image", "Нарисовать картинку"),
    ("ocr", "Прочитать текст с фото"),
    ("providers", "Подключённые провайдеры"),
    ("usage", "Расходы за месяц"),
    ("balance", "Баланс OpenRouter"),
    ("refresh", "Обновить каталог моделей"),
    ("help", "Справка"),
]


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    cfg = get_settings()
    if not cfg.bot_token or not cfg.owner_id:
        sys.exit("Задайте BOT_TOKEN и OWNER_ID в .env (см. .env.example)")

    # Хранилище
    os.makedirs(os.path.dirname(cfg.db_path) or ".", exist_ok=True)
    engine = make_engine(cfg.db_path)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    pool = make_pool(engine)

    # Провайдеры и каталог моделей
    providers = build_providers(cfg)
    models, warnings = await load_catalog(providers)
    catalog = CatalogStore(models, warnings)
    for w in warnings:
        logging.warning("catalog: %s", w)

    bot = Bot(cfg.bot_token)
    dp = Dispatcher()
    dp["catalog"] = catalog
    dp["providers"] = providers
    dp.update.outer_middleware(OwnerOnlyMiddleware(cfg.owner_id))
    dp.update.middleware(DbSessionMiddleware(pool))
    for r in ROUTERS:
        dp.include_router(r)

    await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in COMMANDS])
    logging.info(
        "Бот запущен: %d моделей, провайдеры: %s",
        len(catalog), ", ".join(providers) or "нет",
    )
    try:
        await dp.start_polling(bot)
    finally:
        await bot.session.close()
        await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
