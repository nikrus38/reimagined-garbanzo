"""Шов: рендер ответа в картинку/PDF (Pillow, без нейросети) + настройки."""
import pytest

from bot.db.repo import DEFAULT_SETTINGS
from bot.services import textimage
from bot.services.textimage import render_answer, wrap_text


class FakeFont:
    def getlength(self, s):
        return len(s) * 10


def test_wrap_text_word_wrap():
    lines = wrap_text("aaa bbb ccc", FakeFont(), 70)
    assert lines == ["aaa bbb", "ccc"]


def test_wrap_text_keeps_blank_lines():
    assert wrap_text("a\n\nb", FakeFont(), 100) == ["a", "", "b"]


def test_wrap_text_long_word_cut():
    lines = wrap_text("abcdefghij", FakeFont(), 50)
    assert all(len(x) <= 5 for x in lines)
    assert "".join(lines) == "abcdefghij"


def _require_font():
    if textimage._font(20) is None:
        pytest.skip("нет системного шрифта с кириллицей")


def test_render_jpeg():
    _require_font()
    data = render_answer("Привет, это ответ модели.\nВторая строка.", "jpeg")
    assert data[:2] == b"\xff\xd8"


def test_render_png():
    _require_font()
    data = render_answer("Привет, мир!", "png")
    assert data[:8] == b"\x89PNG\r\n\x1a\n"


def test_render_pdf():
    _require_font()
    data = render_answer("Ответ в PDF", "pdf")
    assert data[:4] == b"%PDF"


def test_render_light_theme_and_long_text():
    _require_font()
    data = render_answer(("строка текста " * 200), "jpeg", light=True)
    assert data[:2] == b"\xff\xd8"


def test_render_empty_raises():
    with pytest.raises(ValueError):
        render_answer("   ", "jpeg")


def test_settings_defaults():
    assert DEFAULT_SETTINGS["render_image"] is False
    assert DEFAULT_SETTINGS["image_format"] == "jpeg"
