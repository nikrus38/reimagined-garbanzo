"""Репозиторий: белый список, per-user настройки/история/расходы/ключи/агрегаторы."""
import json
import secrets as pysecrets
import string
from datetime import datetime, timezone

from sqlalchemy import BigInteger, delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .models import (
    AggregatorRow, DialogRow, InviteRow, MessageRow, ProviderKeyRow, SettingRow, UsageRow, UserRow,
    WebChatRow, WebMessageRow, WebSessionRow,
)

# Все настройки бота и их значения по умолчанию.
DEFAULT_SETTINGS: dict = {
    "current_model": None,   # slug; None = первая доступная модель
    "vision": True,          # принимать фото (vision/OCR)
    "voice": True,           # распознавать голосовые
    "image_gen": True,       # /image
    "streaming": True,       # потоковые ответы
    "markdown": True,       # MarkdownV2 в ответах
    "memory": True,         # помнить историю диалога
    "auto_route": True,      # авто-подмена модели под задачу (фото -> vision-модель)
    "web_auto": True,        # автопоиск: модель сама решает, когда звать web_search
    "render_image": False,   # присылать ответ также картинкой (пост-обработка, без ИИ)
    "image_format": "jpeg",  # jpeg | png | pdf — формат картинки ответа
    "budget_usd": 0.0,       # месячный лимит трат; 0 = без лимита
    "temperature": 0.7,
    "top_p": 1.0,            # 1.0 = не отправлять провайдеру
    "max_tokens": 0,         # 0 = дефолт провайдера
    "system_prompt": "",
    "history_limit": 20,     # сколько последних сообщений помнить
    "history_summary": "",    # резюме старой части диалога (компакция)
    "style_name": "",        # выбранный пресет промпта (для отображения)
    "memory_facts": [],      # долговременные факты о пользователе
    "theme": "",             # тема TMA: "" = как в Telegram, "dark"/"light" = вручную
}

# --- белый список ---

async def is_whitelisted(s: AsyncSession, user_id: int) -> bool:
    row = await s.get(UserRow, user_id)
    return row is not None and row.active


async def add_user(s: AsyncSession, user_id: int, invited_by: int | None = None) -> None:
    s.add(UserRow(user_id=user_id, invited_by=invited_by))
    await s.commit()


async def deactivate_user(s: AsyncSession, user_id: int) -> None:
    row = await s.get(UserRow, user_id)
    if row:
        row.active = False
        await s.commit()


async def list_users(s: AsyncSession) -> list[UserRow]:
    res = await s.execute(select(UserRow).order_by(UserRow.created_at))
    return list(res.scalars())


# --- инвайты ---

def _new_code() -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "".join(pysecrets.choice(alphabet) for _ in range(6))


async def create_invite(s: AsyncSession, created_by: int) -> str:
    code = _new_code()
    s.add(InviteRow(code=code, created_by=created_by))
    await s.commit()
    return code


async def open_invites(s: AsyncSession) -> list[InviteRow]:
    res = await s.execute(select(InviteRow).where(InviteRow.used_by.is_(None)))
    return list(res.scalars())


async def use_invite(s: AsyncSession, code: str, user_id: int) -> bool:
    """Активирует инвайт атомарно: UPDATE WHERE used_by IS NULL (finding 22 race)."""
    code = code.strip().upper()
    # атомарный UPDATE: только если код ещё не использован
    res = await s.execute(
        text("UPDATE invites SET used_by = :u WHERE code = :c AND used_by IS NULL"),
        {"u": user_id, "c": code},
    )
    if res.rowcount == 0:
        return False
    s.add(UserRow(user_id=user_id, invited_by=None))
    await s.commit()
    return True


# --- настройки per-user ---

async def load_settings(s: AsyncSession, user_id: int) -> dict:
    values = dict(DEFAULT_SETTINGS)
    res = await s.execute(select(SettingRow).where(SettingRow.user_id == user_id))
    for row in res.scalars():
        if row.key in values:
            try:
                values[row.key] = json.loads(row.value)
            except (ValueError, TypeError):
                pass
    return values


async def set_setting(s: AsyncSession, user_id: int, key: str, value) -> None:
    await s.merge(SettingRow(user_id=user_id, key=key, value=json.dumps(value, ensure_ascii=False)))
    await s.commit()


async def get_setting(s: AsyncSession, user_id: int, key: str, default=None):
    row = await s.get(SettingRow, (user_id, key))
    if row is None:
        return default
    try:
        return json.loads(row.value)
    except (ValueError, TypeError):
        return default


async def delete_setting(s: AsyncSession, user_id: int, key: str) -> None:
    row = await s.get(SettingRow, (user_id, key))
    if row:
        await s.delete(row)
        await s.commit()


# --- диалоги (чаты) ---

DIALOG_DEFAULT_TITLE = "Новый чат"
DIALOG_TITLE_MAX = 60


def clean_dialog_title(title: str) -> str:
    """Однострочное название чата (пустое -> «Новый чат»)."""
    return " ".join((title or "").split())[:DIALOG_TITLE_MAX] or DIALOG_DEFAULT_TITLE


def _active_key(chat_id: int) -> str:
    return f"active_dialog:{chat_id}"


async def create_dialog(s: AsyncSession, user_id: int, title: str = DIALOG_DEFAULT_TITLE) -> DialogRow:
    row = DialogRow(user_id=user_id, title=clean_dialog_title(title), summary="")
    s.add(row)
    await s.commit()
    await s.refresh(row)
    return row


async def list_dialogs(s: AsyncSession, user_id: int, limit: int = 50) -> list[DialogRow]:
    res = await s.execute(
        select(DialogRow).where(DialogRow.user_id == user_id)
        .order_by(DialogRow.updated_at.desc(), DialogRow.id.desc()).limit(max(1, limit))
    )
    return list(res.scalars())


async def count_dialogs(s: AsyncSession, user_id: int) -> int:
    res = await s.execute(
        select(func.count()).select_from(DialogRow).where(DialogRow.user_id == user_id)
    )
    return int(res.scalar() or 0)


async def get_dialog(s: AsyncSession, user_id: int, dialog_id: int) -> DialogRow | None:
    row = await s.get(DialogRow, dialog_id)
    if row is not None and row.user_id == user_id:
        return row
    return None


async def get_active_dialog(s: AsyncSession, user_id: int, chat_id: int) -> DialogRow | None:
    value = await get_setting(s, user_id, _active_key(chat_id))
    try:
        did = int(value) if value is not None else None
    except (TypeError, ValueError):
        did = None
    return await get_dialog(s, user_id, did) if did else None


async def set_active_dialog(s: AsyncSession, user_id: int, chat_id: int, dialog_id: int) -> bool:
    if await get_dialog(s, user_id, dialog_id) is None:
        return False
    await set_setting(s, user_id, _active_key(chat_id), dialog_id)
    return True


async def ensure_active_dialog(s: AsyncSession, user_id: int, chat_id: int) -> DialogRow:
    """Активный диалог для (user, telegram chat); создаёт первый при необходимости."""
    row = await get_active_dialog(s, user_id, chat_id)
    if row is not None:
        return row
    existing = await list_dialogs(s, user_id, limit=1)
    if existing:
        row = existing[0]
    else:
        row = await create_dialog(s, user_id)
    await set_setting(s, user_id, _active_key(chat_id), row.id)
    return row


async def dialog_counts(s: AsyncSession, dialog_ids: list[int]) -> dict[int, int]:
    if not dialog_ids:
        return {}
    res = await s.execute(
        select(MessageRow.dialog_id, func.count())
        .where(MessageRow.dialog_id.in_(dialog_ids))
        .group_by(MessageRow.dialog_id)
    )
    return {int(did): int(n) for did, n in res.all() if did is not None}


async def rename_dialog(s: AsyncSession, user_id: int, dialog_id: int, title: str) -> bool:
    row = await get_dialog(s, user_id, dialog_id)
    if row is None:
        return False
    row.title = clean_dialog_title(title)
    await s.commit()
    return True


async def auto_title_dialog(s: AsyncSession, user_id: int, dialog_id: int, text: str) -> str | None:
    """Если чат ещё «Новый чат» — назвать по первому сообщению."""
    row = await get_dialog(s, user_id, dialog_id)
    if row is None or row.title not in ("", DIALOG_DEFAULT_TITLE):
        return None
    row.title = clean_dialog_title(text)[:40].strip() or DIALOG_DEFAULT_TITLE
    await s.commit()
    return row.title


async def set_dialog_summary(s: AsyncSession, user_id: int, dialog_id: int, summary: str) -> bool:
    row = await get_dialog(s, user_id, dialog_id)
    if row is None:
        return False
    row.summary = summary or ""
    await s.commit()
    return True


async def clear_dialog(s: AsyncSession, user_id: int, dialog_id: int) -> bool:
    """Очистить историю и резюме одного чата (остальные не трогаем)."""
    row = await get_dialog(s, user_id, dialog_id)
    if row is None:
        return False
    await s.execute(delete(MessageRow).where(MessageRow.dialog_id == dialog_id))
    row.summary = ""
    row.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    await s.commit()
    return True


async def delete_dialog(s: AsyncSession, user_id: int, dialog_id: int,
                        chat_id: int | None = None) -> bool:
    row = await get_dialog(s, user_id, dialog_id)
    if row is None:
        return False
    await s.delete(row)
    await s.execute(delete(MessageRow).where(MessageRow.dialog_id == dialog_id))
    if chat_id is not None and await get_setting(s, user_id, _active_key(chat_id)) == dialog_id:
        setting = await s.get(SettingRow, (user_id, _active_key(chat_id)))
        if setting is not None:
            await s.delete(setting)
    await s.commit()
    return True


# --- история (per-dialog) ---

async def add_message(s: AsyncSession, user_id: int, dialog_id: int, role: str, content: str,
                      chat_id: int | None = None) -> None:
    s.add(MessageRow(user_id=user_id, chat_id=chat_id if chat_id is not None else user_id,
                     dialog_id=dialog_id, role=role, content=content))
    row = await s.get(DialogRow, dialog_id)
    if row is not None and row.user_id == user_id:
        row.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    await s.commit()


async def get_history(s: AsyncSession, dialog_id: int, limit: int) -> list[MessageRow]:
    """Последние `limit` сообщений диалога, от старых к новым."""
    res = await s.execute(
        select(MessageRow).where(MessageRow.dialog_id == dialog_id)
        .order_by(MessageRow.id.desc()).limit(max(0, limit))
    )
    return list(res.scalars())[::-1]


async def clear_history(s: AsyncSession, dialog_id: int) -> None:
    await s.execute(delete(MessageRow).where(MessageRow.dialog_id == dialog_id))
    await s.commit()


async def pop_last_reply(s: AsyncSession, dialog_id: int) -> MessageRow | None:
    """Удаляет последний ответ ассистента (для «Регенерировать»)."""
    res = await s.execute(
        select(MessageRow).where(MessageRow.dialog_id == dialog_id, MessageRow.role == "assistant")
        .order_by(MessageRow.id.desc()).limit(1)
    )
    row = res.scalar_one_or_none()
    if row:
        await s.delete(row)
        await s.commit()
    return row


async def pop_last_user(s: AsyncSession, dialog_id: int) -> MessageRow | None:
    """Удаляет последний user-ряд (для «Регенерировать»: текст вернётся текущим)."""
    res = await s.execute(
        select(MessageRow).where(MessageRow.dialog_id == dialog_id, MessageRow.role == "user")
        .order_by(MessageRow.id.desc()).limit(1)
    )
    row = res.scalar_one_or_none()
    if row:
        await s.delete(row)
        await s.commit()
    return row


async def last_user_text(s: AsyncSession, dialog_id: int) -> str | None:
    res = await s.execute(
        select(MessageRow).where(MessageRow.dialog_id == dialog_id, MessageRow.role == "user")
        .order_by(MessageRow.id.desc()).limit(1)
    )
    row = res.scalar_one_or_none()
    return row.content if row else None


async def keep_last_messages(s: AsyncSession, dialog_id: int, keep: int) -> None:
    """Оставить последние `keep` сообщений диалога, старые удалить."""
    res = await s.execute(
        select(MessageRow.id).where(MessageRow.dialog_id == dialog_id)
        .order_by(MessageRow.id.desc()).limit(keep)
    )
    ids = [r[0] for r in res.all()]
    if ids:
        await s.execute(
            delete(MessageRow).where(MessageRow.dialog_id == dialog_id, MessageRow.id.not_in(ids))
        )
        await s.commit()


# --- расходы per-user ---

async def add_usage(s: AsyncSession, user_id: int, model: str, input_tokens: int,
                    output_tokens: int, cost_usd: float) -> None:
    s.add(UsageRow(user_id=user_id, model=model, input_tokens=input_tokens,
                   output_tokens=output_tokens, cost_usd=cost_usd))
    await s.commit()


def _month_start() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


async def month_cost(s: AsyncSession, user_id: int) -> float:
    res = await s.execute(
        select(func.coalesce(func.sum(UsageRow.cost_usd), 0.0))
        .where(UsageRow.user_id == user_id, UsageRow.created_at >= _month_start())
    )
    return float(res.scalar_one())


async def usage_month(s: AsyncSession, user_id: int) -> list[tuple[str, int, int, float]]:
    """Расходы за месяц, разбивка по моделям."""
    res = await s.execute(
        select(
            UsageRow.model,
            func.coalesce(func.sum(UsageRow.input_tokens), 0),
            func.coalesce(func.sum(UsageRow.output_tokens), 0),
            func.coalesce(func.sum(UsageRow.cost_usd), 0.0),
        ).where(UsageRow.user_id == user_id, UsageRow.created_at >= _month_start())
        .group_by(UsageRow.model)
    )
    return [(r[0], int(r[1]), int(r[2]), float(r[3])) for r in res.all()]


async def spend_by_vendor_month(s: AsyncSession, user_id: int) -> dict[str, float]:
    """Расход за месяц по вендорам (префикс slug'а)."""
    res = await s.execute(
        select(UsageRow.model, func.coalesce(func.sum(UsageRow.cost_usd), 0.0))
        .where(UsageRow.user_id == user_id, UsageRow.created_at >= _month_start())
        .group_by(UsageRow.model)
    )
    out: dict[str, float] = {}
    for slug, cost in res.all():
        vendor = slug.split("/", 1)[0]
        out[vendor] = out.get(vendor, 0.0) + float(cost)
    return out


async def usage_avg(s: AsyncSession, user_id: int, model: str, limit: int = 50) -> tuple[int, int, int]:
    """(средние входные, средние выходные, сколько запросов) — по последним `limit`."""
    res = await s.execute(
        select(UsageRow.input_tokens, UsageRow.output_tokens)
        .where(UsageRow.user_id == user_id, UsageRow.model == model)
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


# --- ключи провайдеров per-user (шифртекст кладёт/читает services.secrets) ---

async def store_key_row(s: AsyncSession, user_id: int, provider: str, token: str) -> None:
    await s.merge(ProviderKeyRow(user_id=user_id, provider=provider, token=token))
    await s.commit()


async def delete_key_row(s: AsyncSession, user_id: int, provider: str) -> None:
    row = await s.get(ProviderKeyRow, (user_id, provider))
    if row:
        await s.delete(row)
        await s.commit()


async def load_key_rows(s: AsyncSession, user_id: int) -> dict[str, str]:
    """{provider: шифртекст} — расшифровкой займётся services.secrets."""
    res = await s.execute(select(ProviderKeyRow).where(ProviderKeyRow.user_id == user_id))
    return {r.provider: r.token for r in res.scalars()}


# --- свои агрегаторы per-user ---

async def add_aggregator(s: AsyncSession, user_id: int, name: str, base_url: str, token: str) -> None:
    await s.merge(AggregatorRow(user_id=user_id, name=name, base_url=base_url, api_key=token))
    await s.commit()


async def delete_aggregator(s: AsyncSession, user_id: int, name: str) -> None:
    row = await s.get(AggregatorRow, (user_id, name))
    if row:
        await s.delete(row)
        await s.commit()


async def list_aggregator_rows(s: AsyncSession, user_id: int) -> list[AggregatorRow]:
    res = await s.execute(select(AggregatorRow).where(AggregatorRow.user_id == user_id))
    return list(res.scalars())


# --- веб-панель: сессии и чаты ---

WEB_SESSION_TTL_DAYS = 30


async def create_web_session(s: AsyncSession, token: str, user_id: int) -> None:
    s.add(WebSessionRow(token=token, user_id=user_id))
    await s.commit()


async def get_web_session_uid(s: AsyncSession, token: str) -> int | None:
    """uid по токену сессии (или None, если нет/истекла)."""
    row = await s.get(WebSessionRow, token)
    if row is None:
        return None
    created = row.created_at
    if created and created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    if created and (datetime.now(timezone.utc) - created).days > WEB_SESSION_TTL_DAYS:
        return None
    return row.user_id


async def create_web_chat(s: AsyncSession, user_id: int, title: str = "Новый чат") -> WebChatRow:
    row = WebChatRow(user_id=user_id, title=title)
    s.add(row)
    await s.commit()
    await s.refresh(row)
    return row


async def list_web_chats(s: AsyncSession, user_id: int) -> list[WebChatRow]:
    res = await s.execute(
        select(WebChatRow).where(WebChatRow.user_id == user_id)
        .order_by(WebChatRow.updated_at.desc(), WebChatRow.id.desc())
    )
    return list(res.scalars())


async def get_web_chat(s: AsyncSession, chat_id: int, user_id: int) -> WebChatRow | None:
    row = await s.get(WebChatRow, chat_id)
    if row is not None and row.user_id == user_id:
        return row
    return None


async def delete_web_chat(s: AsyncSession, chat_id: int, user_id: int) -> None:
    row = await get_web_chat(s, chat_id, user_id)
    if row is None:
        return
    await s.delete(row)
    await s.execute(delete(WebMessageRow).where(WebMessageRow.chat_id == chat_id))
    await s.commit()


async def rename_web_chat(s: AsyncSession, chat_id: int, title: str) -> None:
    row = await s.get(WebChatRow, chat_id)
    if row is not None:
        row.title = title
        await s.commit()


async def add_web_message(s: AsyncSession, chat_id: int, role: str, content: str) -> None:
    s.add(WebMessageRow(chat_id=chat_id, role=role, content=content))
    row = await s.get(WebChatRow, chat_id)
    if row is not None:
        row.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    await s.commit()


async def get_web_messages(s: AsyncSession, chat_id: int, limit: int = 200) -> list[WebMessageRow]:
    """Последние `limit` сообщений чата, от старых к новым."""
    res = await s.execute(
        select(WebMessageRow).where(WebMessageRow.chat_id == chat_id)
        .order_by(WebMessageRow.id.desc()).limit(max(1, limit))
    )
    return list(res.scalars())[::-1]
