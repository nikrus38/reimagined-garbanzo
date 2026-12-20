"""Конфигурация из .env (см. .env.example)."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    bot_token: str = ""
    owner_id: int = 0
    db_path: str = "data/bot.db"

    # Мини-апп «Панель» (Telegram Web App)
    panel_port: int = 8080
    # Кому слушать внутри процесса. 127.0.0.1 для локального запуска;
    # в Docker — 0.0.0.0 (наружу всё равно только localhost хоста: ports "127.0.0.1:8080:8080")
    panel_bind: str = "127.0.0.1"
    # Стабильный HTTPS-URL, если есть домен. Без домена — пусто:
    # cloudflared-туннель (deploy/panel-tunnel.sh) сообщит URL боту сам.
    panel_public_url: str = ""

    # Провайдеры ИИ. Пустое значение = провайдер выключен.
    openai_api_key: str = ""
    openrouter_api_key: str = ""
    anthropic_api_key: str = ""
    gemini_api_key: str = ""
    ollama_base_url: str = ""

    # Любой OpenAI-совместимый провайдер (DeepSeek, Groq, Together, ...).
    compat_name: str = ""
    compat_base_url: str = ""
    compat_api_key: str = ""

    opencode_enabled: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()
