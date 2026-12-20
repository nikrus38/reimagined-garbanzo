"""Шов 3: единый формат сообщений -> формат каждого вендора (чистые функции)."""
from bot.providers.anthropic_provider import to_anthropic_payload
from bot.providers.base import ChatMessage, Part
from bot.providers.gemini_provider import to_gemini_payload
from bot.providers.openai_compat import to_openai_messages

IMG = Part(kind="image", image_b64="QUJD", mime="image/png")


def _messages() -> list[ChatMessage]:
    return [
        ChatMessage("system", [Part(text="Ты helpful.")]),
        ChatMessage("user", [Part(text="Привет"), IMG]),
        ChatMessage("assistant", [Part(text="Привет!")]),
        ChatMessage("user", [Part(text="Что на картинке?")]),
    ]


def test_openai_text_only_is_plain_string():
    msgs = [ChatMessage("user", [Part(text="привет")])]
    out = to_openai_messages(msgs)
    assert out == [{"role": "user", "content": "привет"}]


def test_openai_image_becomes_data_uri():
    out = to_openai_messages(_messages())
    user = out[1]
    assert isinstance(user["content"], list)
    img = user["content"][1]
    assert img["type"] == "image_url"
    assert img["image_url"]["url"] == "data:image/png;base64,QUJD"


def test_openai_keeps_roles():
    out = to_openai_messages(_messages())
    assert [m["role"] for m in out] == ["system", "user", "assistant", "user"]


def test_anthropic_system_extracted():
    system, messages = to_anthropic_payload(_messages())
    assert system == "Ты helpful."
    assert all(m["role"] != "system" for m in messages)
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]


def test_anthropic_image_block():
    _, messages = to_anthropic_payload(_messages())
    img = messages[0]["content"][1]
    assert img == {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}


def test_gemini_system_extracted_and_roles_mapped():
    system, contents = to_gemini_payload(_messages())
    assert system == "Ты helpful."
    assert [c["role"] for c in contents] == ["user", "model", "user"]


def test_gemini_inline_data():
    _, contents = to_gemini_payload(_messages())
    img = contents[0]["parts"][1]
    assert img == {"inline_data": {"mime_type": "image/png", "data": "QUJD"}}
