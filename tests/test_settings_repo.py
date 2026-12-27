"""Шов 5: репозиторий — белый список, per-user настройки/история/расходы/инвайты."""
import pytest
from sqlalchemy import select

from bot.db import repo
from bot.db.models import InviteRow, SettingRow
from bot.db.repo import DEFAULT_SETTINGS

OWNER, ALICE = 1, 2


# --- настройки per-user ---

async def test_defaults_when_empty(session):
    s = await repo.load_settings(session, ALICE)
    assert s["streaming"] is True
    assert s["current_model"] is None
    assert s["temperature"] == 0.7


async def test_settings_isolated_per_user(session):
    await repo.set_setting(session, ALICE, "current_model", "openai/gpt-4o")
    await repo.set_setting(session, OWNER, "current_model", "ollama/llama3")
    assert (await repo.load_settings(session, ALICE))["current_model"] == "openai/gpt-4o"
    assert (await repo.load_settings(session, OWNER))["current_model"] == "ollama/llama3"


async def test_toggle_style_value(session):
    await repo.set_setting(session, ALICE, "vision", False)
    s = await repo.load_settings(session, ALICE)
    assert s["vision"] is False


# --- история (per-user метка, но доступ по chat_id) ---

async def test_history_order_and_limit(session):
    for i in range(5):
        await repo.add_message(session, ALICE, 10, "user", f"m{i}")
    rows = await repo.get_history(session, 10, 3)
    assert [r.content for r in rows] == ["m2", "m3", "m4"]


async def test_history_isolated_per_chat(session):
    await repo.add_message(session, ALICE, 10, "user", "chat10")
    await repo.add_message(session, OWNER, 20, "user", "chat20")
    rows = await repo.get_history(session, 10, 10)
    assert [r.content for r in rows] == ["chat10"]


async def test_clear_history(session):
    await repo.add_message(session, ALICE, 10, "user", "x")
    await repo.clear_history(session, 10)
    assert await repo.get_history(session, 10, 10) == []


async def test_pop_last_reply_only_assistant(session):
    await repo.add_message(session, ALICE, 10, "user", "вопрос")
    await repo.add_message(session, ALICE, 10, "assistant", "ответ1")
    await repo.add_message(session, ALICE, 10, "user", "вопрос2")
    await repo.add_message(session, ALICE, 10, "assistant", "ответ2")

    popped = await repo.pop_last_reply(session, 10)
    assert popped is not None and popped.content == "ответ2"
    rows = await repo.get_history(session, 10, 10)
    assert "ответ2" not in [r.content for r in rows]
    assert "ответ1" in [r.content for r in rows]
    assert await repo.pop_last_reply(session, 999) is None


async def test_pop_last_user(session):
    await repo.add_message(session, ALICE, 10, "user", "вопрос1")
    await repo.add_message(session, ALICE, 10, "assistant", "ответ1")
    await repo.add_message(session, ALICE, 10, "user", "вопрос2")

    popped = await repo.pop_last_user(session, 10)
    assert popped is not None and popped.content == "вопрос2"
    rows = await repo.get_history(session, 10, 10)
    assert [r.content for r in rows] == ["вопрос1", "ответ1"]
    assert await repo.pop_last_user(session, 999) is None


async def test_last_user_text(session):
    await repo.add_message(session, ALICE, 10, "assistant", "ответ")
    assert await repo.last_user_text(session, 10) is None
    await repo.add_message(session, ALICE, 10, "user", "вопрос [фото]")
    assert await repo.last_user_text(session, 10) == "вопрос [фото]"


async def test_keep_last_messages(session):
    for i in range(10):
        await repo.add_message(session, ALICE, 10, "user", f"m{i}")
    await repo.keep_last_messages(session, 10, keep=3)
    rows = await repo.get_history(session, 10, 10)
    assert [r.content for r in rows] == ["m7", "m8", "m9"]


# --- расходы per-user ---

async def test_usage_sums_isolated(session):
    await repo.add_usage(session, OWNER, "openai/gpt-4o", 100, 200, 0.01)
    await repo.add_usage(session, ALICE, "openai/gpt-4o", 50, 50, 0.005)
    await repo.add_usage(session, ALICE, "anthropic/x", 10, 10, 1.0)

    assert abs((await repo.month_cost(session, ALICE)) - 1.005) < 1e-9
    assert abs((await repo.month_cost(session, OWNER)) - 0.01) < 1e-9

    rows = await repo.usage_month(session, ALICE)
    by_model = {m: (i, o, c) for m, i, o, c in rows}
    assert by_model["anthropic/x"] == (10, 10, 1.0)


async def test_spend_by_vendor_month(session):
    await repo.add_usage(session, ALICE, "openai/gpt-4o", 100, 50, 0.01)
    await repo.add_usage(session, ALICE, "openai/o3", 100, 50, 0.02)
    await repo.add_usage(session, ALICE, "google/gemini-2.5-flash", 10, 10, 1.0)
    spend = await repo.spend_by_vendor_month(session, ALICE)
    assert spend["openai"] == 0.03
    assert spend["google"] == 1.0


async def test_usage_avg(session):
    assert await repo.usage_avg(session, ALICE, "openai/gpt-4o") == (0, 0, 0)
    await repo.add_usage(session, ALICE, "openai/gpt-4o", 1000, 500, 0.0075)
    await repo.add_usage(session, ALICE, "openai/gpt-4o", 2000, 1000, 0.015)
    await repo.add_usage(session, OWNER, "openai/gpt-4o", 999, 999, 0.0)  # чужой — не в счёт
    avg_in, avg_out, n = await repo.usage_avg(session, ALICE, "openai/gpt-4o")
    assert n == 2 and avg_in == 1500 and avg_out == 750


# --- белый список и инвайты ---

async def test_whitelist_flow(session):
    assert await repo.is_whitelisted(session, ALICE) is False
    await repo.add_user(session, ALICE, invited_by=OWNER)
    assert await repo.is_whitelisted(session, ALICE) is True
    await repo.deactivate_user(session, ALICE)
    assert await repo.is_whitelisted(session, ALICE) is False


async def test_invites(session):
    code = await repo.create_invite(session, OWNER)
    assert len(code) == 6
    # чужой активирует код
    assert await repo.use_invite(session, code, ALICE) is True
    assert await repo.is_whitelisted(session, ALICE) is True
    # повторное использование того же кода — нельзя
    assert await repo.use_invite(session, code, 33) is False
    assert await repo.is_whitelisted(session, 33) is False


async def test_bad_invite(session):
    assert await repo.use_invite(session, "NOPE42", ALICE) is False
    assert await repo.is_whitelisted(session, ALICE) is False
