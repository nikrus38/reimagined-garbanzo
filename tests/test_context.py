"""Шов: контекст диалога — от истории в БД до payload'а на проводе.

Мок-сервер имитирует OpenAI-совместимый API (так же говорят OpenRouter,
Ollama и compat-провайдеры) и записывает всё, что ему отправили.
"""
import json

import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer

from bot.db import repo
from bot.db.repo import DEFAULT_SETTINGS
from bot.providers.base import ChatMessage, ChatRequest, Part
from bot.providers.openai_compat import OpenAICompatProvider
from bot.services.chat_service import _build_messages


@pytest_asyncio.fixture
async def openai_mock():
    """Локальный OpenAI-совместимый эндпоинт; запоминает последний payload."""
    received = {}

    async def handler(request):
        received["payload"] = await request.json()
        return web.json_response({
            "id": "chatcmpl-mock", "object": "chat.completion", "created": 1700000000,
            "model": "mock",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "окей"},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2},
        })

    app = web.Application()
    app.add_routes([web.post("/v1/chat/completions", handler)])
    server = TestServer(app)
    await server.start_server()
    yield {"url": f"http://127.0.0.1:{server.port}/v1", "received": received}
    await server.close()


# --- чистая сборка контекста ---

class _Row:
    def __init__(self, role, content):
        self.role = role
        self.content = content


def test_builder_system_first_then_history_then_current():
    s = dict(DEFAULT_SETTINGS)
    s["system_prompt"] = "Ты помощник."
    history = [_Row("user", "привет"), _Row("assistant", "здорова")]
    msgs = _build_messages(s, history, "что я сказал?")
    assert [m.role for m in msgs] == ["system", "user", "assistant", "user"]
    assert msgs[-1].parts[0].text == "что я сказал?"


def test_builder_no_history_when_memory_off():
    s = dict(DEFAULT_SETTINGS)
    s["memory"] = False
    history = [_Row("user", "старое сообщение")]
    msgs = _build_messages(s, history, "новое")
    assert [m.role for m in msgs] == ["user"]
    assert msgs[0].parts[0].text == "новое"


def test_builder_image_attached_to_current_only():
    s = dict(DEFAULT_SETTINGS)
    msgs = _build_messages(s, [], "что на фото?", image_b64="QUJD", mime="image/png")
    assert msgs[0].parts[0].kind == "text"
    img = msgs[0].parts[1]
    assert img.kind == "image" and img.image_b64 == "QUJD" and img.mime == "image/png"


def test_builder_facts_injected_as_system():
    s = dict(DEFAULT_SETTINGS)
    s["memory_facts"] = ["живу в Хельсинки", "работаю бэкендером"]
    msgs = _build_messages(s, [], "привет")
    system_parts = [m for m in msgs if m.role == "system"]
    assert len(system_parts) == 1
    fact_text = system_parts[0].parts[0].text
    assert "живу в Хельсинки" in fact_text and "работаю бэкендером" in fact_text
    assert fact_text.startswith("Факты о пользователе")


def test_builder_facts_after_system_prompt():
    s = dict(DEFAULT_SETTINGS)
    s["system_prompt"] = "Ты помощник."
    s["memory_facts"] = ["факт"]
    msgs = _build_messages(s, [], "вопрос")
    assert [m.role for m in msgs] == ["system", "system", "user"]
    assert msgs[0].parts[0].text == "Ты помощник."
    assert "факт" in msgs[1].parts[0].text


def test_builder_context_extra_part():
    s = dict(DEFAULT_SETTINGS)
    msgs = _build_messages(s, [], "📄 file.pdf: проанализируй", context_extra="СОДЕРЖИМОЕ ФАЙЛА")
    assert len(msgs) == 1
    assert msgs[0].parts[0].text.startswith("📄 file.pdf")
    assert msgs[0].parts[1].text == "СОДЕРЖИМОЕ ФАЙЛА"


def test_builder_summary_injected_as_system():
    s = dict(DEFAULT_SETTINGS)
    s["history_summary"] = "пользователь обсуждал проект «Альфа»"
    msgs = _build_messages(s, [], "вопрос", summary=s["history_summary"])
    sys_msgs = [m for m in msgs if m.role == "system"]
    assert len(sys_msgs) == 1
    assert "проект «Альфа»" in sys_msgs[0].parts[0].text
    assert sys_msgs[0].parts[0].text.startswith("Сводка")


def test_builder_summary_skipped_when_memory_off():
    s = dict(DEFAULT_SETTINGS)
    s["memory"] = False
    s["history_summary"] = "старое резюме"
    msgs = _build_messages(s, [], "вопрос", summary=s["history_summary"])
    assert not any(m.role == "system" and "Сводка" in (m.parts[0].text if m.parts else "")
                   for m in msgs)


def test_builder_no_system_when_prompt_empty():
    s = dict(DEFAULT_SETTINGS)
    assert s["system_prompt"] == ""
    msgs = _build_messages(s, [], "вопрос")
    assert msgs[0].role == "user"


# --- полный конвейер: БД -> сборка -> провайдер -> провод ---

async def test_pipeline_db_to_wire(openai_mock, session):
    # пользователь что-то рассказал боту раньше
    await repo.add_message(session, 7, 1, "user", "мой любимый цвет — синий")
    await repo.add_message(session, 7, 1, "assistant", "Запомнил!")
    s = dict(DEFAULT_SETTINGS)
    s["system_prompt"] = "Ты помощник."
    s["memory_facts"] = ["живу в Хельсинки"]

    history = await repo.get_history(session, 1, s["history_limit"])
    msgs = _build_messages(s, history, "Какой у меня любимый цвет?")

    provider = OpenAICompatProvider("mock", "test-key", base_url=openai_mock["url"])
    result = await provider.chat(ChatRequest(model="mock-model", messages=msgs))

    assert result.text == "окей"
    payload = openai_mock["received"]["payload"]
    on_wire = [(m["role"], m["content"]) for m in payload["messages"]]
    assert on_wire == [
        ("system", "Ты помощник."),
        ("system", "Факты о пользователе (учитывай всегда):\n— живу в Хельсинки"),
        ("user", "мой любимый цвет — синий"),
        ("assistant", "Запомнил!"),
        ("user", "Какой у меня любимый цвет?"),
    ]
    assert payload["model"] == "mock-model"


async def test_pipeline_respects_history_limit(openai_mock, session):
    for i in range(30):
        await repo.add_message(session, 7, 1, "user", f"сообщение {i}")
    s = dict(DEFAULT_SETTINGS)
    history = await repo.get_history(session, 1, 10)  # лимит памяти 10
    msgs = _build_messages(s, history, "итак?")
    assert len(msgs) == 11  # 10 истории + текущее

    provider = OpenAICompatProvider("mock", "test-key", base_url=openai_mock["url"])
    await provider.chat(ChatRequest(model="m", messages=msgs))
    payload = openai_mock["received"]["payload"]
    assert len(payload["messages"]) == 11
    # взяты именно ПОСЛЕДНИЕ 10, старые отброшены
    first_history = payload["messages"][0]["content"]
    assert first_history == "сообщение 20"


async def test_wire_roles_preserved_for_vendors(openai_mock):
    """Роли на проводе не перевраны: assistant остаётся assistant."""
    provider = OpenAICompatProvider("mock", "k", base_url=openai_mock["url"])
    req = ChatRequest(model="m", messages=[
        ChatMessage("user", [Part(text="1")]),
        ChatMessage("assistant", [Part(text="2")]),
        ChatMessage("user", [Part(text="3")]),
    ])
    await provider.chat(req)
    roles = [m["role"] for m in openai_mock["received"]["payload"]["messages"]]
    assert roles == ["user", "assistant", "user"]
