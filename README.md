# Личный Telegram-бот для общения с ИИ

Один бот — все ваши ИИ-провайдеры. Пишете сообщением — отвечает выбранная модель.
Пришлёте фото — отвечает vision-модель (или прочитает с него текст: `/ocr`).
Голосовое — распознается и уйдёт в модель текстом. Модели переключаются на лету,
бот сам знает, что каждая умеет (видит картинки, рисует, рассуждает), и все функции
включаются/выключаются в `/settings`.

**Бот строго личный**: отвечает только владельцу (по `OWNER_ID`), остальных молча игнорирует.

## Возможности

- 💬 Чат с историей (память, системный промпт, температура, лимит токенов)
- 🔄 Стриминг ответов, кнопка «Регенерировать»
- 📚 Каталог моделей с **возможностями и ценами**: живые данные OpenRouter + нативные списки
  провайдеров + офлайн-пол `models.json`; фильтры `/models vision`, `/models free`, `/models local`
- 👁 Фото в чат → vision-модель; `/ocr` → извлечение текста с фото
- 🎙 Голосовые → текст (Whisper)
- 🎨 `/image` — генерация картинок (gpt-image)
- 🔌 Интеграции: **OpenAI, OpenRouter, Anthropic (Claude), Google Gemini, локальный Ollama,
  любой OpenAI-совместимый провайдер** (DeepSeek, Groq, Together — через `COMPAT_*`),
  опционально **opencode** (агент для кодинга через CLI)
- 🧭 Авто-маршрутизация: фото пришло к «слепой» модели → бот сам возьмёт vision-модель
- 💸 Подсчёт стоимости каждого ответа, `/usage`, `/balance`, месячный бюджет с авто-стопом
- ⚙️ Переключатели: фото, голос, генерация, стриминг, Markdown, память, автовыбор — в `/settings`
- 🔐 **Ключи через чат**: `/addkey openrouter <ключ>` — бот сразу удаляет сообщение с ключом,
  подтверждение маскирует и стирает через минуту; хранит зашифрованным (Fernet). `/keys`, `/delkey`
- ⏳ Индикатор «бот думает» (анимация), ответ приходит сообщением от ИИ
- 📱 **Мини-апп «Панель»** (Telegram Web App): статус, тумблеры функций, расходы —
  открывается кнопкой меню / командой `/panel`; публикация через Cloudflare-туннель без домена

## Быстрый старт (локально)

```bash
# 1. Python 3.11+ и токен от @BotFather
#    user_id покажет @userinfobot

# 2. Зависимости
python -m venv .venv
.venv/Scripts/pip install .          # Windows (или source .venv/bin/activate && pip install .)
.venv/Scripts/pip install ".[dev]"   # + тесты

# 3. Конфиг
cp .env.example .env                 # заполните BOT_TOKEN, OWNER_ID и нужные ключи

# 4. Запуск
.venv/Scripts/python -m bot.main     # Windows; на *nix: .venv/bin/python -m bot.main
```

Тесты: `.venv/Scripts/python -m pytest`

## Деплой на сервер (VPS)

Бот работает через **long polling** — не нужны публичный IP, домен и сертификаты.
Любой дешёвый VPS (1 vCPU / 512 МБ хватит).

### Вариант 1: Docker (рекомендую)

```bash
# на сервере:
git clone <ваш-репозиторий> && cd <проект>
cp .env.example .env && nano .env    # BOT_TOKEN, OWNER_ID, ключи
docker compose up -d --build

# обновление:
git pull && docker compose up -d --build
# логи:
docker compose logs -f
```

SQLite-база живёт в томе `./data` и переживает пересборки.

### Вариант 2: systemd

```bash
python -m venv .venv && .venv/bin/pip install .
cp .env.example .env && nano .env
sudo cp deploy/telegram-ai-bot.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now telegram-ai-bot
```

## Команды для @BotFather

Бот устанавливает меню команд сам при старте (`set_my_commands`), так что вставлять вручную
не обязательно. Если хотите — BotFather → `/setcommands` → выбрать бота → вставить:

```
start - Статус бота
panel - Панель управления
new - Новый диалог (очистить память)
model - Выбрать модель
models - Каталог моделей
settings - Настройки вкл/выкл
system - Системный промпт
temp - Температура
tokens - Максимум токенов ответа
budget - Месячный лимит трат, $
image - Нарисовать картинку
ocr - Прочитать текст с фото
addkey - Добавить API-ключ (сообщение удалю)
delkey - Удалить API-ключ
keys - Ключи (маскированные)
providers - Подключённые провайдеры
usage - Расходы за месяц
balance - Баланс OpenRouter
refresh - Обновить каталог моделей
help - Справка
```

## Настройка провайдеров (`.env`)

| Переменная | Что даёт |
|---|---|
| `OPENAI_API_KEY` | GPT-модели, Whisper (голос), генерация картинок |
| `OPENROUTER_API_KEY` | **сотни моделей всех вендоров одним ключом** (проще всего начать) |
| `ANTHROPIC_API_KEY` | Claude напрямую |
| `GEMINI_API_KEY` | Gemini напрямую |
| `OLLAMA_BASE_URL` | локальные модели, бесплатно (`http://localhost:11434/v1`) |
| `COMPAT_NAME/BASE_URL/API_KEY` | любой OpenAI-совместимый API (DeepSeek, Groq, …) |
| `OPENCODE_ENABLED=1` | модель «opencode (агент для кодинга)» через установленный CLI |

Достаточно **одного** ключа — бот сразу заработает; `/providers` покажет, что ещё можно подключить.
Ключи OpenAI / OpenRouter / Anthropic / Gemini можно не класть в `.env`, а добавить
прямо в чате: `/addkey openrouter <ключ>` — сообщение удалится, ключ зашифруется.

## Мини-апп «Панель» и туннель

Панель (`/panel`, кнопка меню) — Telegram Web App: статус модели, тумблеры функций,
расходы за месяц. Она слушает `127.0.0.1:8080` рядом с ботом, наружу публикует
cloudflared (quick tunnel, без домена и аккаунта): бот сам получает URL и обновляет
кнопку меню. На сервере туннель — это systemd-сервис (см. `deploy/`), на локальной
машине: `bash deploy/panel-tunnel.sh`. Если есть свой домен — впишите его в
`PANEL_PUBLIC_URL`, туннель не нужен.

Аудит безопасности — `SECURITY.md`.

## Как устроен каталог моделей

Один и тот же slug (например `anthropic/claude-sonnet-4`) может обслуживаться разными
провайдерами: если есть нативный ключ — идём напрямую, иначе — через OpenRouter.
Возможности берутся из OpenRouter API (`input_modalities` → 👁/🎙, `supported_parameters`
→ 🔧/🧠, цены → $/1M токенов), недостающее дополняет `models.json`.
`/refresh` перечитывает каталог без перезапуска.

## Структура

```
bot/
  main.py            # вход, DI (catalog/providers), polling
  config.py          # .env
  db/                # SQLite: настройки, история, расходы
  providers/         # адаптеры: openai_compat (OpenAI/OpenRouter/Ollama/compat), anthropic, gemini, opencode
  catalog/           # возможности моделей, загрузчик, маршрутизация slug->провайдер
  services/          # оркестрация ответа, стоимость
  handlers/          # команды и чат (тонкий клей)
  middlewares/       # auth (только владелец), сессия БД
tests/               # швы: маппинг каталога, маршрутизация, конвертация, cost, репо, auth
models.json          # офлайн-пол каталога
```
