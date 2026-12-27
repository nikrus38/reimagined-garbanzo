"""Доступ: белый список. Владелец — всегда; остальные — из таблицы users.

Чужим доступен только /start (хендлер сам проверит инвайт-код),
все прочие апдейты молча игнорируются. Пропущенным кладём uid в data.
"""
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import repo


class WhitelistMiddleware(BaseMiddleware):
    def __init__(self, owner_id: int):
        self.owner_id = owner_id

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        session: AsyncSession | None = data.get("session")
        if user is None or session is None:
            return None
        if user.id == self.owner_id or await repo.is_whitelisted(session, user.id):
            data["uid"] = user.id
            return await handler(event, data)
        # чужой: пропускаем только /start — хендлер проверит инвайт-код
        message = getattr(event, "message", None) or event
        text = getattr(message, "text", "") or ""
        if text.startswith("/start"):
            data["uid"] = user.id
            return await handler(event, data)
        return None
