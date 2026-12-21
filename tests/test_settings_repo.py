"""Шов 5: репозиторий — настройки, история, расходы (in-memory SQLite)."""
from bot.db import repo


async def test_defaults_when_empty(session):
    s = await repo.load_settings(session)
    assert s["streaming"] is True
    assert s["vision"] is True
    assert s["current_model"] is None
    assert s["temperature"] == 0.7


async def test_set_and_reload_setting(session):
    await repo.set_setting(session, "current_model", "openai/gpt-4o")
    await repo.set_setting(session, "vision", False)
    s = await repo.load_settings(session)
    assert s["current_model"] == "openai/gpt-4o"
    assert s["vision"] is False


async def test_history_order_and_limit(session):
    for i in range(5):
        await repo.add_message(session, 1, "user", f"m{i}")
    rows = await repo.get_history(session, 1, 3)
    assert [r.content for r in rows] == ["m2", "m3", "m4"]  # последние 3, старые -> новые


async def test_history_isolated_per_chat(session):
    await repo.add_message(session, 1, "user", "chat1")
    await repo.add_message(session, 2, "user", "chat2")
    rows = await repo.get_history(session, 1, 10)
    assert [r.content for r in rows] == ["chat1"]


async def test_clear_history(session):
    await repo.add_message(session, 1, "user", "x")
    await repo.clear_history(session, 1)
    assert await repo.get_history(session, 1, 10) == []


async def test_pop_last_reply_only_assistant(session):
    await repo.add_message(session, 1, "user", "вопрос")
    await repo.add_message(session, 1, "assistant", "ответ1")
    await repo.add_message(session, 1, "user", "вопрос2")
    await repo.add_message(session, 1, "assistant", "ответ2")

    popped = await repo.pop_last_reply(session, 1)
    assert popped is not None and popped.content == "ответ2"

    rows = await repo.get_history(session, 1, 10)
    assert "ответ2" not in [r.content for r in rows]
    assert "ответ1" in [r.content for r in rows]  # первый ответ остался

    assert await repo.pop_last_reply(session, 999) is None


async def test_last_user_text(session):
    await repo.add_message(session, 1, "assistant", "ответ")
    assert await repo.last_user_text(session, 1) is None
    await repo.add_message(session, 1, "user", "вопрос [фото]")
    assert await repo.last_user_text(session, 1) == "вопрос [фото]"


async def test_pop_last_user(session):
    await repo.add_message(session, 1, "user", "вопрос1")
    await repo.add_message(session, 1, "assistant", "ответ1")
    await repo.add_message(session, 1, "user", "вопрос2")

    popped = await repo.pop_last_user(session, 1)
    assert popped is not None and popped.content == "вопрос2"
    # вопрос1 и ответ остались, вопрос2 удалён (регенерация вернёт его текущим сообщением)
    rows = await repo.get_history(session, 1, 10)
    assert [r.content for r in rows] == ["вопрос1", "ответ1"]
    assert await repo.pop_last_user(session, 999) is None


async def test_keep_last_messages(session):
    for i in range(10):
        await repo.add_message(session, 1, "user", f"m{i}")
    await repo.keep_last_messages(session, 1, keep=3)
    rows = await repo.get_history(session, 1, 10)
    assert [r.content for r in rows] == ["m7", "m8", "m9"]  # последние 3, порядок сохранён


async def test_usage_sums(session):
    await repo.add_usage(session, "openai/gpt-4o", 100, 200, 0.01)
    await repo.add_usage(session, "openai/gpt-4o", 50, 50, 0.005)
    await repo.add_usage(session, "anthropic/x", 10, 10, 1.0)

    total = await repo.month_cost(session)
    assert abs(total - 1.015) < 1e-9

    rows = await repo.usage_month(session)
    by_model = {m: (i, o, c) for m, i, o, c in rows}
    assert by_model["openai/gpt-4o"] == (150, 250, 0.015)
    assert by_model["anthropic/x"] == (10, 10, 1.0)
