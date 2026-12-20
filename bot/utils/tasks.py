"""Фоновые задачи: create_task с удержанием ссылки.

Без ссылки CPython может собрать ожидающую задачу, и отложенное
удаление сообщения с ключом тихо не выполнится.
"""
import asyncio

_BG_TASKS: set = set()


def spawn(coro) -> None:
    t = asyncio.create_task(coro)
    _BG_TASKS.add(t)
    t.add_done_callback(_BG_TASKS.discard)
