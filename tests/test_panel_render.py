"""Шов: панель рендерится из состояния (модель, провайдеры, настройки)."""
from bot.catalog.capabilities import Capability, ModelInfo
from bot.catalog.store import CatalogStore
from bot.db.repo import DEFAULT_SETTINGS
from bot.handlers.settings_cmd import _funcs_kb, _keys_kb, _main_text

CATALOG = CatalogStore(
    [ModelInfo(slug="openai/gpt-4o", name="GPT-4o",
               capabilities={Capability.TEXT, Capability.VISION, Capability.OCR, Capability.TOOLS})],
    [],
)


class FakeProvider:
    name = "openai"


def test_main_text_shows_model_and_providers():
    s = dict(DEFAULT_SETTINGS)
    s["current_model"] = "openai/gpt-4o"
    text = _main_text(s, CATALOG, {"openai": FakeProvider()}, spent=0.0)
    assert "GPT-4o" in text
    assert "openai" in text
    assert "0.7" in text  # температура по умолчанию


def test_main_text_warns_when_no_key():
    s = dict(DEFAULT_SETTINGS)
    s["current_model"] = "openai/gpt-4o"
    text = _main_text(s, CATALOG, {}, spent=0.0)
    assert "нет ключа" in text


def test_main_text_without_model():
    s = dict(DEFAULT_SETTINGS)
    text = _main_text(s, CATALOG, {}, spent=1.25)
    assert "не выбрана" in text
    assert "$1.25" in text


def test_funcs_kb_contains_all_toggles():
    s = dict(DEFAULT_SETTINGS)
    kb = _funcs_kb(s)
    labels = [b.text for row in kb.inline_keyboard for b in row]
    assert len(labels) == 10  # 9 тумблеров (вкл. автопоиск и картинку) + назад
    assert any("✅" in x for x in labels)
    assert any("Автопоиск" in x for x in labels)
    assert any("картинкой" in x for x in labels)


def test_keys_kb_shows_add_and_back():
    kb = _keys_kb({})
    labels = [b.text for row in kb.inline_keyboard for b in row]
    assert any("➕ OpenRouter" in x for x in labels)
    assert any("Панель" in x for x in labels)
    # с ключом появляется «заменить» и «удалить»
    kb2 = _keys_kb({"openai": "sk-xxxxxxxxxxxx"})
    labels2 = [b.text for row in kb2.inline_keyboard for b in row]
    assert any("🔁 OpenAI" in x for x in labels2)
    assert any("🗑" in x for x in labels2)
