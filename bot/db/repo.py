"""Репозиторий: настройки, история, журнал расходов. Всё через ORM."""
import json
from datetime import datetime, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import MessageRow, SettingRow, UsageRow

# Все настройки бота и их значения по умолчанию.
DEFAULT_SETTINGS: dict = {
    "current_model": None,   # slug; None = первая доступная модель
    "vision": True,          # принимать фото (vision/OCR)
    "voice": True,           # распознавать голосовые
    "image_gen": True,       # /image
    "streaming": True,       # потоковые ответы
    "markdown": True,        # пробовать Markdown в ответах
    "memory": True,          # помнить историю диалога
    "auto_route": True,      # авто-подмена модели под задачу (фото -> vision-модель)
    "budget_usd": 0.0,       # месячный лимит трат; 0 = без лимита
    "temperature": 0.7,
    "top_p": 1.0,            # 1.0 = не отправлять провайдеру
    "max_tokens": 0,         # 0 = дефолт провайдера
    "system_prompt": "",
    "history_limit": 20,     # сколько последних сообщений помнить
    "history_summary": "",    # резюме старой части диалога (компакция)
    "style_name": "",        # выбранный пресет промпта (для отображения)
    "memory_facts": [],      # долговременные факты о пользователе (инжектятся в промпт)
    "web_auto": True,        # автопоиск: модель сама решает, когда звать web_search
}


async def load_settings(s: AsyncSession) -> dict:
    values = dict(DEFAULT_SETTINGS)
    rows = await s.execute(select(SettingRow))
    for row in rows.scalars():
        if row.key in values:
            try:
                values[row.key] = json.loads(row.value)
            except (ValueError, TypeError):
                pass
    return values


async def set_setting(s: AsyncSession, key: str, value) -> None:
    await s.merge(SettingRow(key=key, value=json.dumps(value, ensure_ascii=False)))
    await s.commit()


async def get_setting(s: AsyncSession, key: str, default=None):
    row = await s.get(SettingRow, key)
    if row is None:
        return default
    try:
        return json.loads(row.value)
    except (ValueError, TypeError):
        return default


async def delete_setting(s: AsyncSession, key: str) -> None:
    row = await s.get(SettingRow, key)
    if row:
        await s.delete(row)
        await s.commit()


# --- история ---

async def add_message(s: AsyncSession, chat_id: int, role: str, content: str) -> None:
    s.add(MessageRow(chat_id=chat_id, role=role, content=content))
    await s.commit()


async def get_history(s: AsyncSession, chat_id: int, limit: int) -> list[MessageRow]:
    """Последние `limit` сообщений, от старых к новым."""
    res = await s.execute(
        select(MessageRow).where(MessageRow.chat_id == chat_id)
        .order_by(MessageRow.id.desc()).limit(max(0, limit))
    )
    return list(res.scalars())[::-1]


async def clear_history(s: AsyncSession, chat_id: int) -> None:
    await s.execute(delete(MessageRow).where(MessageRow.chat_id == chat_id))
    await s.commit()


async def pop_last_reply(s: AsyncSession, chat_id: int) -> MessageRow | None:
    """Удаляет последний ответ ассистента (для «Регенерировать»)."""
    res = await s.execute(
        select(MessageRow).where(MessageRow.chat_id == chat_id, MessageRow.role == "assistant")
        .order_by(MessageRow.id.desc()).limit(1)
    )
    row = res.scalar_one_or_none()
    if row:
        await s.delete(row)
        await s.commit()
    return row


async def last_user_text(s: AsyncSession, chat_id: int) -> str | None:
    res = await s.execute(
        select(MessageRow).where(MessageRow.chat_id == chat_id, MessageRow.role == "user")
        .order_by(MessageRow.id.desc()).limit(1)
    )
    row = res.scalar_one_or_none()
    return row.content if row else None


async def keep_last_messages(s: AsyncSession, chat_id: int, keep: int) -> None:
    """Оставить последние `keep` сообщений, старые удалить (после свёртки в резюме)."""
    res = await s.execute(
        select(MessageRow.id).where(MessageRow.chat_id == chat_id)
        .order_by(MessageRow.id.desc()).limit(keep)
    )
    ids = [r[0] for r in res.all()]
    if ids:
        await s.execute(
            delete(MessageRow).where(MessageRow.chat_id == chat_id, MessageRow.id.not_in(ids))
        )
        await s.commit()


async def pop_last_user(s: AsyncSession, chat_id: int) -> MessageRow | None:
    """Удаляет последний user-ряд (для «Регенерировать»: текст вернётся текущим сообщением,
    иначе он продублируется в запросе — раз из истории, раз как новое сообщение)."""
    res = await s.execute(
        select(MessageRow).where(MessageRow.chat_id == chat_id, MessageRow.role == "user")
        .order_by(MessageRow.id.desc()).limit(1)
    )
    row = res.scalar_one_or_none()
    if row:
        await s.delete(row)
        await s.commit()
    return row


# --- расходы ---

async def add_usage(s: AsyncSession, model: str, input_tokens: int, output_tokens: int, cost_usd: float) -> None:
    s.add(UsageRow(model=model, input_tokens=input_tokens, output_tokens=output_tokens, cost_usd=cost_usd))
    await s.commit()


def _month_start() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


async def month_cost(s: AsyncSession) -> float:
    res = await s.execute(
        select(func.coalesce(func.sum(UsageRow.cost_usd), 0.0)).where(UsageRow.created_at >= _month_start())
    )
    return float(res.scalar_one())


async def usage_month(s: AsyncSession) -> list[tuple[str, int, int, float]]:
    """Расходы за месяц, разбивка по моделям."""
    res = await s.execute(
        select(
            UsageRow.model,
            func.coalesce(func.sum(UsageRow.input_tokens), 0),
            func.coalesce(func.sum(UsageRow.output_tokens), 0),
            func.coalesce(func.sum(UsageRow.cost_usd), 0.0),
        ).where(UsageRow.created_at >= _month_start()).group_by(UsageRow.model)
    )
    return [(r[0], int(r[1]), int(r[2]), float(r[3])) for r in res.all()]


async def spend_by_vendor_month(s: AsyncSession) -> dict[str, float]:
    """Расход за месяц по вендорам (префикс slug'а: openai/anthropic/google/...)."""
    res = await s.execute(
        select(UsageRow.model, func.coalesce(func.sum(UsageRow.cost_usd), 0.0))
        .where(UsageRow.created_at >= _month_start()).group_by(UsageRow.model)
    )
    out: dict[str, float] = {}
    for slug, cost in res.all():
        vendor = slug.split("/", 1)[0]
        out[vendor] = out.get(vendor, 0.0) + float(cost)
    return out


async def usage_avg(s: AsyncSession, model: str, limit: int = 50) -> tuple[int, int, int]:
    """(средние входные, средние выходные, сколько запросов) — по последним `limit`."""
    res = await s.execute(
        select(UsageRow.input_tokens, UsageRow.output_tokens)
        .where(UsageRow.model == model)
        .order_by(UsageRow.id.desc()).limit(limit)
    )
    data = res.all()
    if not data:
        return 0, 0, 0
    return (
        sum(r[0] for r in data) // len(data),
        sum(r[1] for r in data) // len(data),
        len(data),
    )
