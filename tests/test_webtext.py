"""Шов: HTML -> текст для /url."""
from bot.utils.webtext import html_to_text

PAGE = """
<html><head><style>body{color:red}</style><script>alert(1)</script></head>
<body><h1>Заголовок</h1>
<p>Первый &amp; абзац</p>
<div>Второй</div>
<script>var x = "не должен попасть";</script>
<p>Третий</p></body></html>
"""


def test_strips_scripts_and_styles():
    text = html_to_text(PAGE)
    assert "не должен попасть" not in text
    assert "color:red" not in text


def test_keeps_visible_text_with_newlines():
    text = html_to_text(PAGE)
    assert "Заголовок" in text
    assert "Первый & абзац" in text   # entities разэкранированы
    assert "Второй" in text
    assert "Третий" in text
    assert "\n" in text               # структурные теги дали переносы


def test_collapses_whitespace():
    text = html_to_text("<p>a</p>   <p>b</p>\n\n\n\n<p>c</p>")
    assert "\n\n\n" not in text
    assert "a" in text and "c" in text


def test_truncates():
    text = html_to_text("x" * 100, limit=10)
    assert len(text) == 10
