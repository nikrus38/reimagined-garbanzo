"""Шов: fallback-кандидаты при ошибке модели."""
from bot.catalog.capabilities import Capability, ModelInfo
from bot.catalog.store import CatalogStore
from bot.services.chat_service import _candidates


class FakeProvider:
    def __init__(self, name):
        self.name = name


def _m(slug, caps=None):
    return ModelInfo(slug=slug, name=slug, capabilities=set(caps or []))


CATALOG_MODELS = [
    _m("openai/gpt-4o", [Capability.TEXT, Capability.VISION]),
    _m("openai/o3", [Capability.TEXT, Capability.REASONING]),
    _m("anthropic/claude-sonnet-4", [Capability.TEXT, Capability.VISION]),
    _m("google/gemini-2.5-pro", [Capability.TEXT, Capability.VISION]),
]


def test_current_model_first():
    providers = {"openai": FakeProvider("openai")}
    catalog = CatalogStore(CATALOG_MODELS, [])
    cur = catalog.find("openai/o3")
    out = _candidates(catalog, providers, cur, need=None)
    assert out[0].slug == "openai/o3"
    assert all(m.slug != "openai/o3" for m in out[1:])


def test_respects_capability_need():
    providers = {"openai": FakeProvider("openai"), "anthropic": FakeProvider("anthropic")}
    catalog = CatalogStore(CATALOG_MODELS, [])
    cur = catalog.find("openai/o3")  # без vision
    out = _candidates(catalog, providers, cur, need=Capability.VISION, limit=3)
    # текущая без vision не кандидат: только vision-модели
    assert all(Capability.VISION in m.capabilities for m in out)
    assert "openai/o3" not in [m.slug for m in out]


def test_caps_at_limit():
    providers = {"openai": FakeProvider("openai"), "anthropic": FakeProvider("anthropic"),
                  "gemini": FakeProvider("gemini")}
    catalog = CatalogStore(CATALOG_MODELS, [])
    out = _candidates(catalog, providers, catalog.find("openai/o3"), need=None, limit=3)
    assert len(out) == 3


def test_limit_one_means_no_fallback():
    providers = {"openai": FakeProvider("openai"), "anthropic": FakeProvider("anthropic")}
    catalog = CatalogStore(CATALOG_MODELS, [])
    out = _candidates(catalog, providers, catalog.find("openai/o3"), need=None, limit=1)
    assert [m.slug for m in out] == ["openai/o3"]


def test_current_unusable_excluded():
    providers = {"anthropic": FakeProvider("anthropic")}  # openai не настроен
    catalog = CatalogStore(CATALOG_MODELS, [])
    out = _candidates(catalog, providers, catalog.find("openai/o3"), need=None)
    assert out and all(m.slug != "openai/o3" for m in out)
    assert out[0].slug == "anthropic/claude-sonnet-4"
