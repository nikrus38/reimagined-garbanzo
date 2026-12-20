"""Расходы: /usage (месяц, по моделям) и /balance (балансы + запас хода)."""
from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.store import CatalogStore
from ..config import Settings
from ..db import repo
from ..services.balance import render_report

router = Router(name="usage")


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
async def cmd_balance(message: Message, session: AsyncSession, catalog: CatalogStore,
                      providers: dict, cfg: Settings):
    """Баланс ключей + на сколько хватит текущей модели."""
    await message.answer(await render_report(session, catalog, providers, cfg))
