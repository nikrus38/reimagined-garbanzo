"""Расходы: /usage (месяц, по моделям) и /balance (кредиты OpenRouter)."""
import httpx
from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import repo

router = Router(name="usage")

OPENROUTER_CREDITS_URL = "https://openrouter.ai/api/v1/credits"


@router.message(Command("usage"))
async def cmd_usage(message: Message, session: AsyncSession):
    rows = await repo.usage_month(session)
    if not rows:
        await message.answer("За этот месяц расходов ещё нет.")
        return
    lines = ["💸 Расходы за месяц:"]
    total = 0.0
    for model, in_tok, out_tok, cost in sorted(rows, key=lambda r: -r[3]):
        lines.append(f"· {model}: {in_tok}+{out_tok} ткн — ${cost:.4f}")
        total += cost
    lines.append(f"\nИтого: ${total:.4f}")
    await message.answer("\n".join(lines))


@router.message(Command("balance"))
async def cmd_balance(message: Message, providers: dict):
    if "openrouter" not in providers:
        await message.answer("Баланс OpenRouter: нужен OPENROUTER_API_KEY в .env.")
        return
    try:
        async with httpx.AsyncClient(timeout=10) as http:
            resp = await http.get(
                OPENROUTER_CREDITS_URL,
                headers={"Authorization": f"Bearer {providers['openrouter'].client.api_key}"},
            )
            resp.raise_for_status()
            data = resp.json().get("data", {})
    except Exception as e:  # noqa: BLE001
        await message.answer(f"Не удалось получить баланс: {e.__class__.__name__}")
        return
    total = data.get("total_credits")
    used = data.get("total_usage")
    if total is None:
        await message.answer("OpenRouter не вернул данные о балансе.")
        return
    await message.answer(f"💰 OpenRouter: куплено ${float(total):.2f}, потрачено ${float(used or 0):.2f}")
