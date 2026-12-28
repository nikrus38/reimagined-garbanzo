"""Подтверждение входа в веб-панель: кнопки «Подтвердить»/«Отклонить» в сообщении бота."""
from aiogram import F, Router
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import repo

router = Router(name="weblogin")


@router.callback_query(F.data.startswith("wl:"))
async def cb_web_login(cb: CallbackQuery, session: AsyncSession):
    # локальный импорт: panel сам импортирует хендлеры (избегаем цикла)
    from ..services.panel import resolve_login
    parts = cb.data.split(":")
    if len(parts) != 3 or parts[2] not in ("0", "1"):
        await cb.answer()
        return
    login_id, approve = parts[1], parts[2] == "1"
    processed, token = resolve_login(login_id, cb.from_user.id, approve)
    if not processed:
        await cb.answer("Запрос устарел или не для вас", show_alert=True)
        return
    if approve and token:
        await repo.create_web_session(session, token, cb.from_user.id)
        await cb.answer("Вход подтверждён ✅")
        if cb.message:
            await cb.message.edit_text("✅ Вход в веб-панель подтверждён. Можно вернуться в браузер.")
    else:
        await cb.answer("Вход отклонён")
        if cb.message:
            await cb.message.edit_text("❌ Вход в веб-панель отклонён.")
