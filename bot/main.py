"""Точка входа. Запуск: python -m bot.main (или docker compose up).

Мидлвари (по порядку):
1. DbSession — сессия БД на каждое обновление (outer);
2. Whitelist — белый список + uid (владелец/инвайты; чужим — только /start с кодом);
3. UserContext — per-user провайдеры и каталог (по ключам пользователя).
"""
import asyncio
import contextlib
import logging
import os
import sys

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand

from .catalog.loader import load_catalog  # noqa: F401 - используется usercontext
from .config import get_settings
from .db import models as db_models  # noqa: F401 - регистрация ORM-таблиц
from .db.base import make_engine, make_pool
from .db.migrate import migrate
from .handlers import ROUTERS
from .middlewares.auth import WhitelistMiddleware
from .middlewares.context import UserContextMiddleware
from .middlewares.db import DbSessionMiddleware
from .services.panel import start_panel

COMMANDS: list[tuple[str, str]] = [
    ("start", "Старт (или /start КОД приглашения)"),
    ("panel", "Панель управления"),
    ("chats", "Мои чаты — переключить контекст"),
    ("new", "Новый чат"),
    ("reset", "Очистить память текущего чата"),
    ("rename", "Переименовать текущий чат"),
    ("history", "Показать историю текущего чата"),
    ("model", "Выбрать модель"),
    ("models", "Каталог моделей"),
    ("settings", "Панель управления"),
    ("image", "Нарисовать картинку"),
    ("ocr", "Прочитать текст с фото"),
    ("url", "Пересказать страницу по ссылке"),
    ("web", "Поиск в интернете"),
    ("remember", "Запомнить факт обо мне"),
    ("addkey", "Добавить свой API-ключ"),
    ("keys", "Мои ключи (маски)"),
    ("delkey", "Удалить ключ"),
    ("addagg", "Добавить свой агрегатор"),
    ("listagg", "Мои агрегаторы"),
    ("delagg", "Удалить агрегатор"),
    ("providers", "Мои интеграции"),
    ("usage", "Расходы за месяц"),
    ("balance", "Баланс и на сколько хватит"),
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

    # Хранилище + авто-миграция на мульти-пользовательскую схему
    os.makedirs(os.path.dirname(cfg.db_path) or ".", exist_ok=True)
    engine = make_engine(cfg.db_path)
    await migrate(engine, cfg.owner_id)
    pool = make_pool(engine)

    bot = Bot(cfg.bot_token)
    dp = Dispatcher()
    dp.update.outer_middleware(DbSessionMiddleware(pool))
    dp.update.middleware(WhitelistMiddleware(cfg.owner_id))
    dp.update.middleware(UserContextMiddleware(cfg))
    for r in ROUTERS:
        dp.include_router(r)

    await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in COMMANDS])
    # НЕ сбрасываем кнопку меню при старте — туннель установит web-app кнопку сам
    # (сброс раньше делался для отладки TMA, теперь он ломает UX)

    # Мини-апп «Панель»: локальный aiohttp; наружу публикует туннель,
    # который сообщит URL через /internal/set-url — кнопка меню появится сама
    panel_runner = await start_panel(cfg, bot, pool)

    logging.info("Бот запущен (белый список включён, панель на %s:%s)",
                 cfg.panel_bind, cfg.panel_port)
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
