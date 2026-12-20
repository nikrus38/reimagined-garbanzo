"""Smoke: всё приложение импортируется без ошибок (ловит битые импорты по всему коду)."""


def test_import_everything():
    import bot.main  # noqa: F401
    import bot.handlers  # noqa: F401
    from bot.catalog.store import CatalogStore  # noqa: F401
    from bot.providers.registry import build_providers  # noqa: F401
