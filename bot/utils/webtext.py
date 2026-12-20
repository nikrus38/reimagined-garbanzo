"""HTML -> читаемый текст (для /url: резюме страниц)."""
import html as html_mod
import re


def html_to_text(page: str, limit: int = 40_000) -> str:
    """Убирает скрипты/стили/теги, возвращает текст. Чистая функция."""
    # служебные блоки целиком
    page = re.sub(r"(?is)<(script|style|noscript|svg|head)[^>]*>.*?</\1>", " ", page)
    # структурные теги -> переводы строк
    page = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr)>", "\n", page)
    # остальные теги выкидываем
    page = re.sub(r"(?s)<[^>]+>", " ", page)
    text = html_mod.unescape(page)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    text = text.strip()
    return text[:limit]
