"""Основной чат: текст, фото, голосовые, кнопка «Регенерировать».

Этот роутер подключается ПОСЛЕДНИМ: он ловит всё, что не перехватили
команды и FSM-состояния.
"""
import base64

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.store import CatalogStore
from ..config import Settings
from ..db import repo
from ..providers.base import LLMProvider, ProviderError
from ..services import chat_service

router = Router(name="chat")


@router.message(F.photo)
async def on_photo(message: Message, bot: Bot, session: AsyncSession, catalog: CatalogStore, providers: dict, cfg: Settings):
    buf = await bot.download(message.photo[-1])
    b64 = base64.b64encode(buf.getvalue()).decode()
    caption = message.caption or ""
    await chat_service.answer(
        message,
        text=caption or "Опиши, что на изображении.",
        # в историю — слова пользователя (или нейтральная метка), не служебный промпт
        save_label=caption or "📷 [фото без подписи]",
        image_b64=b64, mime="image/jpeg",
        cfg=cfg,
        catalog=catalog, providers=providers, session=session,
    )


@router.message(F.voice)
async def on_voice(message: Message, bot: Bot, session: AsyncSession, catalog: CatalogStore, providers: dict, cfg: Settings):
    s = await repo.load_settings(session)
    if not s["voice"]:
        await message.answer("🎙 Распознавание голоса выключено. Включить: /settings")
        return
    if "openai" not in providers:
        await message.answer("🎙 Распознавание голоса требует OPENAI_API_KEY (Whisper) в .env.")
        return
    buf = await bot.download(message.voice)
    status = await message.answer("🎙 Распознаю…")
    try:
        text = await providers["openai"].transcribe(buf.getvalue(), "audio/ogg")
    except ProviderError as e:
        await status.edit_text(f"⚠️ {e}")
        return
    if not text.strip():
        await status.edit_text("🎙 Не смог разобрать речь.")
        return
    await status.delete()
    await chat_service.answer(
        message, text=text,
        cfg=cfg,
        catalog=catalog, providers=providers, session=session,
        extra_note=f"🎙 «{text[:60]}{'…' if len(text) > 60 else ''}»",
    )


@router.callback_query(F.data == "stopgen")
async def cb_stopgen(cb: CallbackQuery):
    """⏹ Стоп: отменяет текущую генерацию в этом чате."""
    chat_id = cb.message.chat.id if cb.message else None
    ev = chat_service.STOP_EVENTS.get(chat_id) if chat_id else None
    if ev is not None:
        ev.set()
        await cb.answer("⏹ Останавливаю…")
    else:
        await cb.answer("Уже отвечено")


@router.callback_query(F.data == "rg")
async def on_regenerate(cb: CallbackQuery, session: AsyncSession, catalog: CatalogStore, providers: dict, cfg: Settings):
    await cb.answer()
    if not cb.message:
        return
    chat_id = cb.message.chat.id
    await repo.pop_last_reply(session, chat_id)
    # удаляем и user-ряд: его текст вернётся текущим сообщением,
    # иначе модель увидела бы его дважды (из истории + как новое)
    user_row = await repo.pop_last_user(session, chat_id)
    if not user_row:
        await cb.message.answer("Контекст потерян — просто напишите сообщение заново.")
        return
    # Фото в регенерации не восстанавливаем: история хранит только текст.
    await chat_service.answer(
        cb.message, text=user_row.content.removesuffix(" [фото]"),
        cfg=cfg,
        catalog=catalog, providers=providers, session=session,
    )


@router.callback_query(F.data == "cont")
async def on_continue(cb: CallbackQuery, session: AsyncSession, catalog: CatalogStore, providers: dict, cfg: Settings):
    """▶️ Продолжить: модель видит историю и дописывает ответ."""
    await cb.answer()
    if not cb.message:
        return
    await chat_service.answer(
        cb.message, text="Продолжи с того места, где остановился.",
        cfg=cfg,
        catalog=catalog, providers=providers, session=session,
        save_label="▶️ продолжение ответа",
    )


@router.message(F.text)
async def on_text(message: Message, session: AsyncSession, catalog: CatalogStore, providers: dict, cfg: Settings):
    await chat_service.answer(
        message, text=message.text or "",
        cfg=cfg,
        catalog=catalog, providers=providers, session=session,
    )
