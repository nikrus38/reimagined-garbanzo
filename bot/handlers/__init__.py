"""Роутеры хендлеров.

Порядок важен: settings и keys (FSM/Command-перехваты) должны идти
раньше chat, иначе служебные сообщения улетят в модель как обычный текст.
"""
from . import chat, commands, keys_cmd, media, models_cmd, providers_cmd, settings_cmd, usage_cmd, weblogin

ROUTERS = [
    settings_cmd.router,
    keys_cmd.router,
    weblogin.router,
    media.router,
    models_cmd.router,
    providers_cmd.router,
    usage_cmd.router,
    commands.router,
    chat.router,  # ловит всё — последним
]
