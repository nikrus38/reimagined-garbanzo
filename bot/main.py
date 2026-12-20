"""Точка входа. Запуск: python -m bot.main (или docker compose up)."""
import asyncio
import contextlib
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
from .providers.registry import build_providers, make_provider
from .services.panel import set_menu_button, start_panel
from .services.secrets import load_keys

COMMANDS: list[tuple[str, str]] = [
    ("start", "Статус бота"),
    ("panel", "Панель управления"),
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
    ("addkey", "Добавить API-ключ (сообщение удалю)"),
    ("delkey", "Удалить API-ключ"),
    ("keys", "Ключи (маскированные)"),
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

    # Провайдеры: env + чат-ключи (чат-ключи главнее)
    providers = build_providers(cfg)
    async with pool() as session:
        chat_keys = await load_keys(session)
    for name, key in chat_keys.items():
        try:
            providers[name] = make_provider(name, key)
            logging.info("провайдер %s включён ключом из чата", name)
        except ValueError:
            logging.warning("в БД лежит неподдерживаемый ключ %s — игнорирую", name)

    # Каталог моделей
    models, warnings = await load_catalog(providers)
    catalog = CatalogStore(models, warnings)
    for w in warnings:
        logging.warning("catalog: %s", w)

    bot = Bot(cfg.bot_token)
    dp = Dispatcher()
    dp["cfg"] = cfg
    dp["catalog"] = catalog
    dp["providers"] = providers
    dp.update.outer_middleware(OwnerOnlyMiddleware(cfg.owner_id))
    dp.update.middleware(DbSessionMiddleware(pool))
    for r in ROUTERS:
        dp.include_router(r)

    # Мини-апп «Панель»: локальный aiohttp; наружу публикует cloudflared
    panel_runner = await start_panel(cfg, bot, pool, catalog, providers)

    await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in COMMANDS])
    if cfg.panel_public_url:
        await set_menu_button(bot, cfg.panel_public_url)
        logging.info("кнопка меню «Панель» -> %s", cfg.panel_public_url)
    else:
        logging.info("панель ждёт туннель: запустите deploy/panel-tunnel.sh — кнопка меню появится сама")

    logging.info(
        "Бот запущен: %d моделей, провайдеры: %s",
        len(catalog), ", ".join(providers) or "нет",
    )
    try:
        await dp.start_polling(bot)
    finally:
        with contextlib.suppress(Exception):
            await panel_runner.cleanup()
        await bot.session.close()
        await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
