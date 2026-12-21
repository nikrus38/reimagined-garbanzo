"""Хелперы отправки: длинные сообщения, MarkdownV2 (telegramify) с фолбэком."""
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup, Message
from telegramify_markdown import markdownify

LIMIT = 3800


def split_text(text: str, limit: int = LIMIT) -> list[str]:
    """Режем по абзацам/строкам, не рвём посреди слова где можно."""
    parts: list[str] = []
    rest = text
    while len(rest) > limit:
        cut = rest.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(rest[:cut])
        rest = rest[cut:].lstrip("\n")
    if rest:
        parts.append(rest)
    return parts or [""]


def _md(text: str) -> str:
    """LLM-markdown -> валидный Telegram MarkdownV2. Пусто = не отрендерилось."""
    try:
        return markdownify(text)
    except Exception:  # noqa: BLE001
        return ""


def _is_parse_error(e: TelegramBadRequest) -> bool:
    return "parse" in str(e).lower()


def _is_not_modified(e: TelegramBadRequest) -> bool:
    return "not modified" in str(e).lower()


async def _try_edit(msg: Message, text: str, parse_mode: str | None) -> bool:
    if parse_mode == "MarkdownV2":
        rendered = _md(text)
        if rendered:
            try:
                await msg.edit_text(rendered, parse_mode="MarkdownV2",
                                    disable_web_page_preview=True)
                return True
            except TelegramBadRequest as e:
                if _is_not_modified(e):
                    return True
                if not _is_parse_error(e):
                    raise
        # не отрендерилось или сломанный MarkdownV2 -> чистый текст
        try:
            await msg.edit_text(text, disable_web_page_preview=True)
            return True
        except TelegramBadRequest as e:
            if _is_not_modified(e):
                return True
            if _is_parse_error(e):
                return True
            raise
    try:
        await msg.edit_text(text, parse_mode=parse_mode, disable_web_page_preview=True)
        return True
    except TelegramBadRequest as e:
        if _is_parse_error(e):
            return False  # просим вызывающего отправить без разметки
        if _is_not_modified(e):
            return True
        raise


async def _try_send(bot: Bot, chat_id: int, text: str, parse_mode: str | None,
                    reply_markup: InlineKeyboardMarkup | None = None) -> Message:
    if parse_mode == "MarkdownV2":
        rendered = _md(text)
        if rendered:
            try:
                return await bot.send_message(chat_id, rendered, parse_mode="MarkdownV2",
                                              disable_web_page_preview=True,
                                              reply_markup=reply_markup)
            except TelegramBadRequest as e:
                if not _is_parse_error(e):
                    raise
        return await bot.send_message(chat_id, text, disable_web_page_preview=True,
                                      reply_markup=reply_markup)
    try:
        return await bot.send_message(chat_id, text, parse_mode=parse_mode,
                                      disable_web_page_preview=True, reply_markup=reply_markup)
    except TelegramBadRequest as e:
        if _is_parse_error(e):
            return await bot.send_message(chat_id, text, disable_web_page_preview=True,
                                          reply_markup=reply_markup)
        raise


async def send_long(
    target: Message | None,
    text: str,
    *,
    parse_mode: str | None = None,
    reply_markup: InlineKeyboardMarkup | None = None,
    bot: Bot | None = None,
    chat_id: int | None = None,
) -> None:
    """Отправляет текст любой длины: первый кусок редактирует target (если дан),
    остальные шлёт новыми сообщениями. Плохой Markdown откатывает на чистый текст."""
    chunks = split_text(text)
    first, rest = chunks[0], chunks[1:]

    if target is not None:
        try:
            ok = await _try_edit(target, first, parse_mode)
        except TelegramBadRequest:
            ok = await _try_edit(target, first, None)
        if not ok:
            await _try_edit(target, first, None)
        if reply_markup:
            try:
                await target.edit_reply_markup(reply_markup=reply_markup)
            except TelegramBadRequest:
                pass
        bot, chat_id = target.bot, target.chat.id
    elif bot is not None and chat_id is not None:
        await _try_send(bot, chat_id, first, parse_mode, reply_markup)
    else:
        return

    for chunk in rest:
        await _try_send(bot, chat_id, chunk, parse_mode if target is None else None)
