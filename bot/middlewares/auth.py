"""Auth: бот личный — отвечает только владельцу, остальных молча игнорирует."""
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject


class OwnerOnlyMiddleware(BaseMiddleware):
    def __init__(self, owner_id: int):
        self.owner_id = owner_id

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        # fail-closed: без настроенного OWNER_ID бот не отвечает никому
        if not self.owner_id:
            return None
        user = data.get("event_from_user")
        if user is None or user.id != self.owner_id:
            return None  # чужие — игнор, без ответа (не даём перебор)
        return await handler(event, data)
