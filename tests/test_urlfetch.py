"""Шов: ссылки из текста + канонический инструмент fetch_url."""
from bot.providers.base import FETCH_URL_TOOL
from bot.services.urlfetch import extract_first_url


def test_extract_first_url_plain():
    assert extract_first_url("Открой https://example.com/page?a=1 и скажи главное") == (
        "https://example.com/page?a=1"
    )


def test_extract_first_url_strips_trailing_punctuation():
    assert extract_first_url("Смотри https://example.com/news.") == "https://example.com/news"
    assert extract_first_url("(https://example.com/a), далее") == "https://example.com/a"
    assert extract_first_url("https://example.com/x?y=1, https://other.ru") == (
        "https://example.com/x?y=1"
    )


def test_extract_first_url_none():
    assert extract_first_url("просто текст без ссылок") is None
    assert extract_first_url("") is None
    assert extract_first_url("ftp://example.com/file") is None


def test_fetch_url_tool_schema():
    assert FETCH_URL_TOOL["name"] == "fetch_url"
    params = FETCH_URL_TOOL["parameters"]
    assert params["required"] == ["url"]
    assert params["properties"]["url"]["type"] == "string"
    assert FETCH_URL_TOOL["description"]
