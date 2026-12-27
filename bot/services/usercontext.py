"""Контекст пользователя: свои провайдеры, свой каталог моделей.

Правило белого списка: каждый живёт на СВОИХ ключах. env-ключи (OpenRouter
и прочие из .env) доступны только владельцу и чужим не отдаются.
Каталог кэшируется на 10 минут и инвалидируется при смене ключей/агрегаторов.
"""
import logging
import time

from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.loader import load_catalog
from ..catalog.store import CatalogStore
from ..config import Settings
from ..db import repo
from ..providers.base import LLMProvider
from ..providers.openai_compat import OpenAICompatProvider
from ..providers.registry import build_providers, make_provider
from .secrets import CHAT_KEY_PROVIDERS, load_aggs, load_keys

log = logging.getLogger(__name__)

CATALOG_TTL_S = 600  # 10 минут
_catalogs: dict[int, tuple[int, float, CatalogStore]] = {}  # user_id -> (version, ts, store)
_catalog_version = 0


def invalidate_catalogs() -> None:
    """Вызывается при добавлении/удалении ключей и агрегаторов."""
    global _catalog_version
    _catalog_version += 1
    _catalogs.clear()


async def get_providers(session: AsyncSession, cfg: Settings, user_id: int) -> dict[str, LLMProvider]:
    """Провайдеры пользователя: свои ключи + свои агрегаторы (+ env только у владельца)."""
    providers: dict[str, LLMProvider] = {}
    if user_id == cfg.owner_id:
        providers.update(build_providers(cfg))
    keys = await load_keys(session, user_id)
    for name in CHAT_KEY_PROVIDERS:
        if keys.get(name):
            providers[name] = make_provider(name, keys[name])
    for agg in await load_aggs(session, user_id):
        providers[agg["name"]] = OpenAICompatProvider(
            agg["name"], agg["api_key"], base_url=agg["base_url"]
        )
    return providers


async def get_catalog(
    session: AsyncSession, cfg: Settings, user_id: int, providers: dict[str, LLMProvider]
) -> CatalogStore:
    """Каталог моделей пользователя (кэш 10 минут, живёт в памяти процесса)."""
    global _catalog_version
    cached = _catalogs.get(user_id)
    if cached and cached[0] == _catalog_version and time.monotonic() - cached[1] < CATALOG_TTL_S:
        return cached[2]
    models, warnings = await load_catalog(providers)
    store = CatalogStore(models, warnings)
    _catalogs[user_id] = (_catalog_version, time.monotonic(), store)
    return store
