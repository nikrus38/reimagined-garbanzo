"""Шов 6: auth-middleware — только владелец, остальные молча игнорируются."""
from bot.middlewares.auth import OwnerOnlyMiddleware

OWNER = 100500


class FakeUser:
    def __init__(self, id: int):
        self.id = id


async def _handler(event, data):
    data["called"] = True
    return "ok"


async def test_owner_allowed():
    mw = OwnerOnlyMiddleware(OWNER)
    data = {"event_from_user": FakeUser(OWNER)}
    assert await mw(_handler, "event", data) == "ok"
    assert data.get("called") is True


async def test_stranger_silently_dropped():
    mw = OwnerOnlyMiddleware(OWNER)
    data = {"event_from_user": FakeUser(OWNER + 1)}
    assert await mw(_handler, "event", data) is None
    assert "called" not in data  # хендлер не выполнялся


async def test_no_user_dropped():
    mw = OwnerOnlyMiddleware(OWNER)
    assert await mw(_handler, "event", {}) is None


async def test_zero_owner_id_drops_everyone():
    # не настроен OWNER_ID -> бот никому не отвечает (fail-closed)
    mw = OwnerOnlyMiddleware(0)
    data = {"event_from_user": FakeUser(0)}
    assert await mw(_handler, "event", data) is None
