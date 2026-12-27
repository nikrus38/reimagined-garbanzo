"""Per-user контекст: провайдеры и каталог пользователя в каждое обновление.

Заполняет data["cfg"], data["providers"], data["catalog"] для пропущенного
auth-мидлварью uid. Хендлеры получают их по имени — как раньше,
но теперь это КОНТЕКСТ КОНКРЕТНОГО пользователя.
"""
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

from ..services import usercontext


class UserContextMiddleware(BaseMiddleware):
    def __init__(self, cfg):
        self.cfg = cfg

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        uid = data.get("uid")
        session = data.get("session")
        if uid is None or session is None:
            return await handler(event, data)
        data["cfg"] = self.cfg
        data["providers"] = await usercontext.get_providers(session, self.cfg, uid)
        data["catalog"] = await usercontext.get_catalog(
            session, self.cfg, uid, data["providers"]
        )
        return await handler(event, data)
