"""Клавиатуры: выбор модели и переключатели настроек."""
import math

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from ..catalog.capabilities import ModelInfo
from ..catalog.loader import hash_slug

PAGE_SIZE = 8


def models_kb(models: list[ModelInfo], page: int, current: str | None) -> InlineKeyboardMarkup:
    pages = max(1, math.ceil(len(models) / PAGE_SIZE))
    page = page % pages
    rows = []
    for m in models[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]:
        mark = "✅ " if m.slug == current else ""
        label = f"{mark}{m.badges()} {m.name}"[:64]
        rows.append([InlineKeyboardButton(text=label, callback_data=f"ms:{hash_slug(m.slug)}")])
    if pages > 1:
        rows.append([
            InlineKeyboardButton(text="◀️", callback_data=f"mp:{(page - 1) % pages}"),
            InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"),
            InlineKeyboardButton(text="▶️", callback_data=f"mp:{(page + 1) % pages}"),
        ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


SETTINGS_META: list[tuple[str, str]] = [
    ("vision", "📷 Чтение фото (vision + OCR)"),
    ("voice", "🎙 Голос → текст"),
    ("image_gen", "🎨 Генерация картинок (/image)"),
    ("streaming", "⚡ Стриминг ответов"),
    ("markdown", "📝 Markdown в ответах"),
    ("memory", "🧠 Память диалога"),
    ("auto_route", "🧭 Автовыбор модели под задачу"),
]


def settings_kb(s: dict) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(
            text=f"{'✅' if s[k] else '❌'} {label}",
            callback_data=f"st:{k}",
        )]
        for k, label in SETTINGS_META
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)
