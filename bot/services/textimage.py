"""Рендер текста ответа в картинку (JPEG/PNG) или PDF — чисто пост-обработка.

Без нейросети и без браузера: Pillow рисует текст системным шрифтом
с кириллицей (на сервере — DejaVu Sans из fonts-dejavu-core).
"""
import io
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

WIDTH = 900
PAD = 36
FONT_SIZE = 25
LINE_H = int(FONT_SIZE * 1.5)
MAX_CHARS = 6000     # дальше текст обрезается с «…»
MAX_H = 8000         # предел высоты картинки (лимиты Telegram: стороны < 10000)
FORMATS = ("jpeg", "png", "pdf")

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/Library/Fonts/Arial.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
]


def _font(size: int = FONT_SIZE):
    env = os.environ.get("RENDER_FONT", "")
    paths = ([env] if env else []) + FONT_CANDIDATES
    for p in paths:
        if p and Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:  # noqa: BLE001
                continue
    return None


def wrap_text(text: str, font, max_width: int) -> list[str]:
    """Перенос по словам с сохранением абзацев (чистая функция)."""
    out: list[str] = []
    for raw in text.splitlines():
        if not raw.strip():
            out.append("")
            continue
        cur = ""
        for word in raw.split(" "):
            trial = word if not cur else cur + " " + word
            if font.getlength(trial) <= max_width:
                cur = trial
                continue
            if cur:
                out.append(cur)
            # слишком длинное слово режем по символам
            w = word
            while font.getlength(w) > max_width:
                cut = len(w)
                while cut > 1 and font.getlength(w[:cut]) > max_width:
                    cut -= 1
                out.append(w[:cut])
                w = w[cut:]
            cur = w
        out.append(cur)
    return out


def render_answer(text: str, fmt: str = "jpeg", light: bool = False) -> bytes:
    """Текст -> байты JPEG/PNG/PDF. Бросает RuntimeError, если нечем рисовать."""
    text = (text or "").strip()
    if not text:
        raise ValueError("пустой текст")
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS].rstrip() + "\n…"
    font = _font(FONT_SIZE)
    if font is None:
        raise RuntimeError("нет шрифта с кириллицей")

    max_w = WIDTH - PAD * 2
    lines = wrap_text(text, font, max_w)
    max_lines = max(1, (MAX_H - PAD * 2) // LINE_H)
    if len(lines) > max_lines:
        lines = lines[: max_lines - 1] + ["…"]

    h = PAD * 2 + LINE_H * len(lines)
    if light:
        bg, fg, acc = (250, 249, 246), (32, 36, 43), (168, 90, 40)
    else:
        bg, fg, acc = (21, 23, 28), (233, 236, 242), (245, 168, 110)

    img = Image.new("RGB", (WIDTH, h), bg)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 5, h], fill=acc)  # тонкая акцентная полоса слева
    y = PAD
    for ln in lines:
        if ln:
            d.text((PAD, y), ln, font=font, fill=fg)
        y += LINE_H

    buf = io.BytesIO()
    if fmt == "pdf":
        img.save(buf, "PDF", resolution=120)
    elif fmt == "png":
        img.save(buf, "PNG", optimize=True)
    else:
        img.save(buf, "JPEG", quality=85, optimize=True)
    return buf.getvalue()
