"""Чтение страницы по URL: для инструмента fetch_url и ссылок в чате."""
import re

from ..utils.urlguard import safe_get
from ..utils.webtext import html_to_text

MAX_FETCH_CHARS = 40_000
_URL_RE = re.compile(r'https?://[^\s<>"\']+')
_URL_TAIL = ".,;:!?)»…"


async def fetch_page(url: str, limit: int = MAX_FETCH_CHARS) -> str:
    """GET через SSRF-guard и HTML -> читаемый текст."""
    resp = await safe_get(url, timeout=20)
    resp.raise_for_status()
    return html_to_text(resp.text, limit=limit)


def extract_first_url(text: str) -> str | None:
    """Первая ссылка из текста без хвостовой пунктуации (чистая функция)."""
    m = _URL_RE.search(text or "")
    if not m:
        return None
    return m.group(0).rstrip(_URL_TAIL)
