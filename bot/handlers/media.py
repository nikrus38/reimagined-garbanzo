"""Медиа: /image (генерация), /ocr (текст с фото), приём фото/голоса в чат."""
import base64

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, Message
from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.store import CatalogStore
from ..db import repo
from ..providers.base import LLMProvider, ProviderError
from ..services import chat_service

router = Router(name="media")

OCR_PROMPT = (
    "Извлеки весь текст с этого изображения дословно, сохраняя структуру (абзацы, списки, таблицы). "
    "Выведи только найденный текст без комментариев. Если текста нет — напиши: «Текст не найден»."
)


@router.message(Command("image"))
async def cmd_image(message: Message, command: CommandObject, session: AsyncSession, providers: dict):
    prompt = (command.args or "").strip()
    s = await repo.load_settings(session)
    if not s["image_gen"]:
        await message.answer("🎨 Генерация картинок выключена. Включить: /settings")
        return
    if "openai" not in providers:
        await message.answer("Генерация картинок требует OPENAI_API_KEY в .env (модели gpt-image).")
        return
    if not prompt:
        await message.answer("Использование: /image <описание картинки>")
        return
    status = await message.answer("🎨 Рисую…")
    try:
        png = await providers["openai"].generate_image(prompt)
    except ProviderError as e:
        await status.edit_text(f"⚠️ {e}")
        return
    await message.answer_photo(photo=BufferedInputFile(png, filename="image.png"))
    await status.delete()


@router.message(Command("ocr"))
async def cmd_ocr(message: Message, bot: Bot, session: AsyncSession, catalog: CatalogStore, providers: dict):
    s = await repo.load_settings(session)
    if not s["vision"]:
        await message.answer("📷 Обработка фото выключена. Включить: /settings")
        return
    target = message if message.photo else (
        message.reply_to_message if message.reply_to_message and message.reply_to_message.photo else None
    )
    if target is None or not target.photo:
        await message.answer("Прикрепите фото к сообщению с /ocr или ответьте /ocr на фото.")
        return
    buf = await bot.download(target.photo[-1])
    b64 = base64.b64encode(buf.getvalue()).decode()
    await chat_service.answer(
        message, text=OCR_PROMPT, image_b64=b64, mime="image/jpeg",
        catalog=catalog, providers=providers, session=session,
        extra_note="🔍 читаю текст с фото",
    )
