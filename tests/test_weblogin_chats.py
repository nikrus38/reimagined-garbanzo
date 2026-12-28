"""Шов: веб-сессии, веб-чаты (несколько диалогов), логика входа по ID."""
from bot.db import repo


async def test_web_session_roundtrip(session):
    await repo.create_web_session(session, "tok123", 42)
    assert await repo.get_web_session_uid(session, "tok123") == 42
    assert await repo.get_web_session_uid(session, "nope") is None


async def test_web_chats_crud_and_isolation(session):
    c1 = await repo.create_web_chat(session, 7)
    c2 = await repo.create_web_chat(session, 7)
    assert c1.id != c2.id

    await repo.add_web_message(session, c1.id, "user", "привет")
    await repo.add_web_message(session, c1.id, "assistant", "здравствуйте")
    msgs = await repo.get_web_messages(session, c1.id)
    assert [m.content for m in msgs] == ["привет", "здравствуйте"]

    # чужой пользователь чат не видит
    assert await repo.get_web_chat(session, c1.id, 8) is None
    assert await repo.get_web_chat(session, c1.id, 7) is not None

    chats = await repo.list_web_chats(session, 7)
    assert {c.id for c in chats} == {c1.id, c2.id}

    await repo.rename_web_chat(session, c1.id, "Тема")
    assert (await repo.get_web_chat(session, c1.id, 7)).title == "Тема"

    await repo.delete_web_chat(session, c1.id, 7)
    assert await repo.get_web_chat(session, c1.id, 7) is None
    assert await repo.get_web_messages(session, c1.id) == []


async def test_web_messages_limit_keeps_last(session):
    c = await repo.create_web_chat(session, 7)
    for i in range(6):
        await repo.add_web_message(session, c.id, "user", f"m{i}")
    msgs = await repo.get_web_messages(session, c.id, limit=3)
    assert [m.content for m in msgs] == ["m3", "m4", "m5"]


async def test_resolve_login():
    from bot.services import panel

    panel._logins.clear()
    try:
        panel._logins["L1"] = {"uid": 5, "status": "pending", "exp": panel.time.time() + 60, "token": None}
        ok, token = panel.resolve_login("L1", 6, True)  # чужой uid
        assert not ok and token is None
        ok, token = panel.resolve_login("L1", 5, True)
        assert ok and token
        assert panel._logins["L1"]["status"] == "ok"
        ok2, _ = panel.resolve_login("L1", 5, True)  # повторно нельзя
        assert not ok2

        panel._logins["L2"] = {"uid": 5, "status": "pending", "exp": panel.time.time() + 60, "token": None}
        ok, tok = panel.resolve_login("L2", 5, False)
        assert ok and tok is None
        assert panel._logins["L2"]["status"] == "no"

        panel._logins["L3"] = {"uid": 5, "status": "pending", "exp": panel.time.time() - 1, "token": None}
        ok, _ = panel.resolve_login("L3", 5, True)
        assert not ok
        assert panel._logins["L3"]["status"] == "expired"
    finally:
        panel._logins.clear()
