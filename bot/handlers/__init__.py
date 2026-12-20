"""Роутеры хендлеров.

Порядок важен: settings (FSM-перехват следующего сообщения) должен идти
раньше chat, иначе системный промпт улетит в модель как обычный текст.
"""
from . import chat, commands, media, models_cmd, providers_cmd, settings_cmd, usage_cmd

ROUTERS = [
    settings_cmd.router,
    media.router,
    models_cmd.router,
    providers_cmd.router,
    usage_cmd.router,
    commands.router,
    chat.router,  # ловит всё — последним
]
