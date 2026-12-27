"""Расходы: /usage (месяц, по моделям) и /balance (балансы + запас хода)."""
from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.store import CatalogStore
from ..config import Settings
from ..db import repo
from ..services.balance import render_report, usage_month_text

router = Router(name="usage")


@router.message(Command("usage"))
async def cmd_usage(message: Message, session: AsyncSession, uid: int):
    rows = await repo.usage_month(session, uid)
    await message.answer(usage_month_text(rows))


@router.message(Command("balance"))
async def cmd_balance(message: Message, session: AsyncSession, catalog: CatalogStore,
                      providers: dict, cfg: Settings, uid: int):
    """Баланс ключей + на сколько хватит текущей модели."""
    await message.answer(await render_report(session, catalog, providers, cfg, uid))
