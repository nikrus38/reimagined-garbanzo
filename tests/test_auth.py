"""Шов: доступ — белый список + per-user провайдеры/каталог."""

from bot.config import Settings
from bot.db import repo
from bot.middlewares.auth import WhitelistMiddleware
from bot.services import usercontext

OWNER, ALICE, STRANGER = 1, 2, 3


class FakeUser:
    def __init__(self, id: int):
        self.id = id


class FakeSessionPool:
    """aiogram-подобный пул: отдаёт один и тот же session-фикстурный объект."""
    def __init__(self, session):
        self.session = session

    def __call__(self):
        return self.session


async def _handler(event, data):
    data["called"] = True
    return "ok"


async def test_owner_always_allowed(session):
    mw = WhitelistMiddleware(OWNER)
    data = {"event_from_user": FakeUser(OWNER), "session": session}
    assert await mw(_handler, "event", data) == "ok"
    assert data.get("uid") == OWNER


async def test_whitelisted_user_allowed(session):
    await repo.add_user(session, ALICE, invited_by=OWNER)
    mw = WhitelistMiddleware(OWNER)
    data = {"event_from_user": FakeUser(ALICE), "session": session}
    assert await mw(_handler, "event", data) == "ok"
    assert data.get("uid") == ALICE


async def test_stranger_silently_dropped(session):
    mw = WhitelistMiddleware(OWNER)
    data = {"event_from_user": FakeUser(STRANGER), "session": session}
    assert await mw(_handler, "event", data) is None
    assert "called" not in data


async def test_stranger_start_with_invite_code_passes(session):
    code = await repo.create_invite(session, OWNER)
    mw = WhitelistMiddleware(OWNER)

    class Msg:
        text = f"/start {code}"

    class Ev:
        message = Msg()

    data = {"event_from_user": FakeUser(STRANGER), "session": session}
    assert await mw(_handler, Ev(), data) == "ok"  # пропущено — хендлер проверит код
    assert data.get("uid") == STRANGER


async def test_revoked_user_dropped(session):
    await repo.add_user(session, ALICE, invited_by=OWNER)
    await repo.deactivate_user(session, ALICE)
    mw = WhitelistMiddleware(OWNER)
    data = {"event_from_user": FakeUser(ALICE), "session": session}
    assert await mw(_handler, "event", data) is None


# --- per-user провайдеры ---

async def test_providers_isolated_per_user(session):
    cfg = Settings(bot_token="t", owner_id=OWNER)
    # у Алисы — свой ключ; у владельца — env + свой
    from bot.services import secrets as sec
    await sec.store_key(session, ALICE, "openrouter", "sk-or-alice-key-12345")
    await sec.store_key(session, OWNER, "openai", "sk-owner-openai-key")

    alice_p = await usercontext.get_providers(session, cfg, ALICE)
    owner_p = await usercontext.get_providers(session, cfg, OWNER)

    assert "openrouter" in alice_p and "openai" not in alice_p
    # владелец: свой openai ключ есть, алисов openrouter — нет
    assert "openai" in owner_p and "openrouter" not in owner_p


async def test_owner_gets_env_providers(session):
    cfg = Settings(bot_token="t", owner_id=OWNER, openrouter_api_key="sk-env-or")
    owner_p = await usercontext.get_providers(session, cfg, OWNER)
    alice_p = await usercontext.get_providers(session, cfg, ALICE)
    # env-ключ владельца не виден чужим
    assert "openrouter" in owner_p
    assert "openrouter" not in alice_p


async def test_catalog_cached_and_invalidated(session):
    cfg = Settings(bot_token="t", owner_id=OWNER)
    c1 = await usercontext.get_catalog(session, cfg, OWNER, {})
    c2 = await usercontext.get_catalog(session, cfg, OWNER, {})
    assert c1 is c2  # кэш работает
    usercontext.invalidate_catalogs()
    c3 = await usercontext.get_catalog(session, cfg, OWNER, {})
    assert c3 is not c1
