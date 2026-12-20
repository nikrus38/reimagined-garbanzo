"""Медиа: документы (PDF/текст/код), /url (резюме страниц), /web (поиск Tavily),
/image (генерация), /ocr (текст с фото)."""
import base64
import io
from pathlib import Path

import httpx
from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, Message
from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.store import CatalogStore
from ..config import Settings
from ..db import repo
from ..providers.base import LLMProvider, ProviderError
from ..services import chat_service
from ..utils.webtext import html_to_text

router = Router(name="media")

OCR_PROMPT = (
    "Извлеки весь текст с этого изображения дословно, сохраняя структуру (абзацы, списки, таблицы). "
    "Выведи только найденный текст без комментариев. Если текста нет — напиши: «Текст не найден»."
)

DOC_TEXT_EXTS = {
    ".txt", ".md", ".csv", ".tsv", ".json", ".py", ".js", ".ts", ".html", ".css",
    ".sql", ".yaml", ".yml", ".log", ".xml", ".sh", ".java", ".go", ".rs", ".c", ".cpp",
}
MAX_DOC_CHARS = 60_000
MAX_URL_CHARS = 40_000
MAX_SEARCH_CHARS = 30_000


# --- документы ---

@router.message(F.document)
async def on_document(message: Message, bot: Bot, session: AsyncSession,
                      catalog: CatalogStore, providers: dict):
    doc = message.document
    name = doc.file_name or "file"
    ext = Path(name).suffix.lower()
    if ext not in DOC_TEXT_EXTS and ext != ".pdf":
        await message.answer(
            f"📄 «{ext or name}» не читаю. Понимаю: PDF, TXT, MD, CSV, JSON, код, логи."
        )
        return
    if doc.file_size and doc.file_size > 20 * 1024 * 1024:
        await message.answer("Файл больше 20 МБ — Telegram не отдаст его боту.")
        return

    status = await message.answer("📄 Читаю файл…")
    buf = await bot.download(doc)
    raw = buf.getvalue()
    try:
        if ext == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(raw))
            content = "\n".join((page.extract_text() or "") for page in reader.pages[:50])
        else:
            content = raw.decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        await status.edit_text(f"⚠️ Не смог прочитать: {e.__class__.__name__}")
        return
    if not content.strip():
        await status.edit_text("⚠️ В файле не нашёл текста (скан без OCR?).")
        return
    if len(content) > MAX_DOC_CHARS:
        content = content[:MAX_DOC_CHARS] + "\n…(обрезано)"
    await status.delete()

    caption = message.caption or "Проанализируй файл: главное, выводы, на что обратить внимание."
    await chat_service.answer(
        message, text=f"📄 {name}: {caption}", context_extra=content,
        catalog=catalog, providers=providers, session=session,
    )


# --- страница по ссылке ---

@router.message(Command("url"))
async def cmd_url(message: Message, command: CommandObject, session: AsyncSession,
                  catalog: CatalogStore, providers: dict):
    url = (command.args or "").strip()
    if not url.startswith(("http://", "https://")):
        await message.answer("Использование: /url <ссылка> — прочитаю страницу и отвечу по ней.")
        return
    status = await message.answer("🔗 Открываю страницу…")
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as http:
            resp = await http.get(
                url, headers={"User-Agent": "Mozilla/5.0 (compatible; personal-ai-bot)"}
            )
            resp.raise_for_status()
            content = html_to_text(resp.text, limit=MAX_URL_CHARS)
    except Exception as e:  # noqa: BLE001
        await status.edit_text(f"⚠️ Страница не открылась: {e.__class__.__name__}")
        return
    if not content.strip():
        await status.edit_text("⚠️ На странице не нашёл текста.")
        return
    await status.delete()
    await chat_service.answer(
        message, text=f"🔗 {url}: перескажи страницу по пунктам, выдели главное",
        context_extra=content, catalog=catalog, providers=providers, session=session,
    )


# --- веб-поиск (Tavily, опционально) ---

@router.message(Command("web"))
async def cmd_web(message: Message, command: CommandObject, session: AsyncSession,
                  catalog: CatalogStore, providers: dict, cfg: Settings):
    query = (command.args or "").strip()
    if not cfg.tavily_api_key:
        await message.answer(
            "🔍 Поиск выключен: добавьте бесплатный ключ Tavily (tavily.com) в .env: TAVILY_API_KEY=…"
        )
        return
    if not query:
        await message.answer("Использование: /web <запрос> — найду и соберу ответ со ссылками.")
        return
    status = await message.answer("🔍 Ищу…")
    try:
        async with httpx.AsyncClient(timeout=20) as http:
            resp = await http.post(
                "https://api.tavily.com/search",
                headers={"Authorization": f"Bearer {cfg.tavily_api_key}"},
                json={"query": query, "max_results": 5},
            )
            resp.raise_for_status()
            results = resp.json().get("results", [])
    except Exception as e:  # noqa: BLE001
        await status.edit_text(f"⚠️ Поиск не удался: {e.__class__.__name__}")
        return
    if not results:
        await status.edit_text("🔍 Ничего не нашёл. Уточните запрос.")
        return
    blocks = []
    for i, r in enumerate(results, 1):
        title = (r.get("title") or "")[:120]
        url = r.get("url") or ""
        snippet = (r.get("content") or "")[:1500]
        blocks.append(f"[{i}] {title}\n{url}\n{snippet}")
    context = "\n\n".join(blocks)[:MAX_SEARCH_CHARS]
    await status.delete()
    await chat_service.answer(
        message, text=f"🔍 «{query}»: ответь по источникам ниже, приведи ссылки [n]",
        context_extra=context, catalog=catalog, providers=providers, session=session,
    )


# --- картинка и OCR ---

@router.message(Command("image"))
async def cmd_image(message: Message, command: CommandObject, session: AsyncSession, providers: dict):
    prompt = (command.args or "").strip()
    s = await repo.load_settings(session)
    if not s["image_gen"]:
        await message.answer("🎨 Генерация картинок выключена. Панель → ⚙️ Функции")
        return
    if "openai" not in providers:
        await message.answer("Генерация картинок требует ключа OpenAI (панель → 🔑 Ключи → ➕).")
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
        await message.answer("📷 Обработка фото выключена. Панель → ⚙️ Функции")
        return
    # /ocr — текстовая команда: фото может быть только в сообщении-ответе
    target = message.reply_to_message if message.reply_to_message and message.reply_to_message.photo else None
    if target is None:
        await message.answer("Ответьте /ocr на фото (reply) — прочитаю с него текст.")
        return
    buf = await bot.download(target.photo[-1])
    b64 = base64.b64encode(buf.getvalue()).decode()
    await chat_service.answer(
        message, text=OCR_PROMPT, image_b64=b64, mime="image/jpeg",
        save_label="🔍 извлечение текста с фото",
        catalog=catalog, providers=providers, session=session,
        extra_note="🔍 читаю текст с фото",
    )
