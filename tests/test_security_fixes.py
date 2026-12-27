"""Шов: безопасность — internal-токен, reserved names, initData freshness, invite race."""
import time

import pytest
from sqlalchemy import select

from bot.db import repo
from bot.db.models import InviteRow, UserRow
from bot.services.panel import (
    get_internal_token, validate_init_data, _has_internal_token, _safe_slug, RESERVED_PROVIDER_NAMES,
)
from bot.middlewares.auth import WhitelistMiddleware

OWNER, ALICE = 1, 2


# --- internal-токен ---

def test_internal_token_generated():
    t = get_internal_token()
    assert len(t) >= 32


def test_internal_token_stable():
    assert get_internal_token() == get_internal_token()


class FakeReq:
    def __init__(self, auth):
        self.headers = {"Authorization": auth} if auth else {}


def test_has_internal_token():
    t = get_internal_token()
    assert _has_internal_token(FakeReq(f"Bearer {t}"))
    assert not _has_internal_token(FakeReq("Bearer wrong"))
    assert not _has_internal_token(FakeReq(""))


# --- reserved names ---

def test_reserved_names():
    assert "openai" in RESERVED_PROVIDER_NAMES
    assert "ollama" in RESERVED_PROVIDER_NAMES
    assert "groq" in RESERVED_PROVIDER_NAMES
    assert "myapi" not in RESERVED_PROVIDER_NAMES


# --- initData freshness (finding 20) ---

def test_initdata_fresh():
    import hashlib, hmac as hm
    token = "123:test"
    fresh = str(int(time.time()))
    pairs = {"auth_date": fresh, "user": '{"id":1}'}
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hm.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    pairs["hash"] = hm.new(secret, check.encode(), hashlib.sha256).hexdigest()
    from urllib.parse import urlencode
    assert validate_init_data(urlencode(pairs), token) is not None


def test_initdata_stale_rejected():
    import hashlib, hmac as hm
    token = "123:test"
    stale = str(int(time.time()) - 25 * 3600)  # 25 часов
    pairs = {"auth_date": stale, "user": '{"id":1}'}
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hm.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    pairs["hash"] = hm.new(secret, check.encode(), hashlib.sha256).hexdigest()
    from urllib.parse import urlencode
    assert validate_init_data(urlencode(pairs), token) is None  # отвергнут


# --- XSS slug sanitization (finding 4) ---

def test_safe_slug():
    # слэш — легитимный разделитель, сохраняем
    assert _safe_slug("openai/gpt-4o") == "openai/gpt-4o"
    # опасные символы заменяются
    bad = _safe_slug("evil'onclick=alert(1)")
    assert "'" not in bad and "(" not in bad and "=" not in bad
    bad2 = _safe_slug('x"><script>')
    for ch in ('"', "<", ">", "'", "(", ")"):
        assert ch not in bad2, f"символ {ch!r} не удалён из {bad2!r}"


# --- /start точный матч (finding 19) ---

class FakeUser:
    def __init__(self, id):
        self.id = id


class FakeMsg:
    def __init__(self, text):
        self.text = text


async def _handler(event, data):
    data["called"] = True
    return "ok"


async def test_startfoo_dropped(session):
    mw = WhitelistMiddleware(OWNER)
    ev = FakeMsg("/startfoo hi")
    data = {"event_from_user": FakeUser(999), "session": session}
    assert await mw(_handler, ev, data) is None  # не пропущено
    assert "called" not in data


async def test_start_exact_passes(session):
    mw = WhitelistMiddleware(OWNER)
    ev = FakeMsg("/start")
    data = {"event_from_user": FakeUser(999), "session": session}
    assert await mw(_handler, ev, data) == "ok"


async def test_start_with_code_passes(session):
    mw = WhitelistMiddleware(OWNER)
    ev = FakeMsg("/start ABC123")
    data = {"event_from_user": FakeUser(999), "session": session}
    assert await mw(_handler, ev, data) == "ok"


# --- invite atomicity (finding 22) ---

async def test_invite_single_use(session):
    code = await repo.create_invite(session, OWNER)
    # дважды — второй должен провалиться
    assert await repo.use_invite(session, code, ALICE) is True
    assert await repo.use_invite(session, code, 33) is False
    assert await repo.is_whitelisted(session, ALICE) is True
    assert await repo.is_whitelisted(session, 33) is False


# --- groq_env owner-only (finding 13/21) ---

def test_groq_env_owner_only():
    from bot.config import Settings
    from bot.services import stt
    cfg = Settings(bot_token="t", owner_id=OWNER, groq_api_key="gsk-x")
    # владелец
    assert stt.choose_engine(cfg, {}, uid=OWNER) == "groq_env"
    # чужой — env не тратим
    assert stt.choose_engine(cfg, {}, uid=ALICE) == "local"
