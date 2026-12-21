"""Шов: парсер DuckDuckGo Lite и форматирование результатов (без ключей)."""
from bot.services.websearch import _unwrap_ddg_url, format_results, parse_ddg_lite

# разметка lite-страницы DDG: ссылки могут идти и href-после-class, и class-после-href
DDG_HTML = """
<table>
<tr><td><a rel="nofollow" href="/l/?uddg=https%3A%2F%2Fexample.com%2Fa&amp;rut=abc" class='result-link'>Статья <b>про X</b></a></td></tr>
<tr><td class='result-snippet'>Короткое <b>описание</b> статьи про X</td></tr>
<tr><td><a class="result-link" href="https://example.com/b">Вторая ссылка</a></td></tr>
<tr><td class="result-snippet">Сниппет второй</td></tr>
<tr><td><a class="result-link" href="https://duckduckgo.com/ad">Реклама DDG</a></td></tr>
</table>
"""


def test_parse_ddg_lite_both_attribute_orders():
    results = parse_ddg_lite(DDG_HTML)
    urls = [r["url"] for r in results]
    assert "https://example.com/a" in urls      # uddg-обёртка развёрнута
    assert "https://example.com/b" in urls
    assert "https://duckduckgo.com/ad" not in urls  # служебные/рекламные отброшены


def test_parse_ddg_lite_strips_html_in_title_and_snippet():
    results = parse_ddg_lite(DDG_HTML)
    first = results[0]
    assert "Статья про X" in first["title"]
    assert "описание" in first["content"]
    assert "<b>" not in first["content"]


def test_unwrap_keeps_plain_urls():
    assert _unwrap_ddg_url("https://example.com/x") == "https://example.com/x"
    assert _unwrap_ddg_url("https://duckduckgo.com/l/?uddg=https%3A%2F%2Fy.ru%2Fz") == "https://y.ru/z"


def test_empty_html_gives_empty():
    assert parse_ddg_lite("") == []
    assert parse_ddg_lite("<html>нет результатов</html>") == []


def test_format_results_numbered_blocks():
    out = format_results([{"title": "T", "url": "https://u", "content": "C"}])
    assert out.startswith("[1] T\nhttps://u\nC")
    assert format_results([]) == ""
