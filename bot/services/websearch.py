"""Веб-поиск без ключей: DuckDuckGo Lite (+ Tavily как премиум, если есть ключ).

Модель дергает это через встроенный инструмент web_search (автопоиск),
ручной вариант — команда /web.
"""
import logging
import re
from urllib.parse import parse_qsl, unquote, urlparse

import httpx

from ..config import Settings
from ..utils.webtext import html_to_text

log = logging.getLogger(__name__)

DDG_LITE_URL = "https://lite.duckduckgo.com/lite/"
TAVILY_URL = "https://api.tavily.com/search"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko)"

# --- парсер lite-страницы DuckDuckGo (чистая функция, тестируется) ---

_LINK_RE = re.compile(
    r"<a[^>]*?(?:class=['\"]result-link['\"][^>]*?href=['\"]([^'\"]+)['\"]"
    r"|href=['\"]([^'\"]+)['\"][^>]*?class=['\"]result-link['\"])[^>]*>(.*?)</a>",
    re.I | re.S,
)
_SNIPPET_RE = re.compile(
    r"<td[^>]*class=['\"]result-snippet['\"][^>]*>(.*?)</td>", re.I | re.S
)


def _unwrap_ddg_url(url: str) -> str:
    """DDG оборачивает внешние ссылки в /l/?uddg=<encoded> — разворачиваем."""
    try:
        if "uddg=" in url:
            params = dict(parse_qsl(urlparse(url).query))
            if params.get("uddg"):
                return unquote(params["uddg"])
    except ValueError:
        pass
    return url


def parse_ddg_lite(html: str) -> list[dict]:
    """HTML lite-страницы DDG -> [{title, url, content}]. Чистая функция."""
    snippets = [_clean(s) for s in _SNIPPET_RE.findall(html)]
    results = []
    for i, (href_a, href_b, title) in enumerate(_LINK_RE.findall(html)):
        url = _unwrap_ddg_url(href_a or href_b)
        title_t = _clean(title)
        # служебные ссылки DDG (яндекс-редиректы, реклама) пропускаем
        if not url.startswith("http") or "duckduckgo.com" in url:
            continue
        results.append({
            "title": title_t[:120],
            "url": url,
            "content": snippets[i] if i < len(snippets) else "",
        })
    return results[:8]


def _clean(fragment: str) -> str:
    text = html_to_text(fragment, limit=2000)
    return text.replace("\n", " ").strip()


# --- поиск ---

async def ddg_search(query: str, max_results: int = 5) -> list[dict]:
    """DuckDuckGo Lite без ключа. Может rate-limit'ить — вызывающий ловит."""
    async with httpx.AsyncClient(timeout=15, follow_redirects=True) as http:
        resp = await http.get(
            DDG_LITE_URL,
            params={"q": query},
            headers={"User-Agent": UA, "Accept-Language": "ru,en"},
        )
        resp.raise_for_status()
    results = parse_ddg_lite(resp.text)
    return results[:max_results]


async def tavily_search(api_key: str, query: str, max_results: int = 5) -> list[dict]:
    async with httpx.AsyncClient(timeout=20) as http:
        resp = await http.post(
            TAVILY_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            json={"query": query, "max_results": max_results},
        )
        resp.raise_for_status()
        return [
            {
                "title": (r.get("title") or "")[:120],
                "url": r.get("url") or "",
                "content": (r.get("content") or "")[:1500],
            }
            for r in resp.json().get("results", [])
        ]


async def web_search(cfg: Settings, query: str, max_results: int = 5, owner: bool = False) -> list[dict]:
    """Единая точка: Tavily (премиум, только владелец с ключом) иначе DuckDuckGo (без ключа)."""
    if owner and cfg and getattr(cfg, "tavily_api_key", ""):
        try:
            results = await tavily_search(cfg.tavily_api_key, query, max_results)
            if results:
                return results
        except Exception as e:  # noqa: BLE001 - премиум упал -> фолбэк на безключевой
            log.warning("tavily не ответил (%s), пробую DuckDuckGo", e.__class__.__name__)
    return await ddg_search(query, max_results)


def format_results(results: list[dict], limit_chars: int = 30_000) -> str:
    """Результаты -> контекст для модели: нумерованные источники."""
    blocks = []
    for i, r in enumerate(results, 1):
        blocks.append(f"[{i}] {r['title']}\n{r['url']}\n{r['content'][:1500]}")
    return "\n\n".join(blocks)[:limit_chars]
