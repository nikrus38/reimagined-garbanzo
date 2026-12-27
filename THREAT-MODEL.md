# Threat model: personal multi-user Telegram AI bot
<!-- threat-model-format: 1 -->

## System
Личный Telegram-бот на Python (aiogram 3): мульти-пользовательский, белый список по инвайт-кодам,
каждый пользователь на своих API-ключах (шифруются). Часть репозитория не шиппится в прод-контейнер
(Dockerfile копирует только `bot/`, `models.json`, `pyproject.toml`): `tests/`, `scripts/`,
`deploy/`, `graphify-out/` не развёрнуты. Прод-факты: один VPS, Docker, бот ходит в Telegram
long-pollingом (входящих портов нет), мини-апп-панель слушает localhost хоста и публикуется
исходящим cloudflared quick-tunnelом (HTTPS, URL эфемерный). Внутри панели aiohttp:
`/api/*` валидируют подпись initData (HMAC от BOT_TOKEN) и белый список.

## Principals
- P1 Чужой в Telegram (не в белом списке): контролирует любые сообщения/колбэки/голосовые от
  своего аккаунта. Доверен: ничего. Единственный ожидаемый путь — `/start КОД` (проверка кода).
- P2 Белый пользователь (не владелец): контролирует свои сообщения, фото, голосовые, документы,
  ссылки `/url`, свои API-ключи и **свои агрегаторы** (`имя + base_url + ключ` через `/addagg`
  и панель), запросы своей панели (initData). Доверен: только своим данным.
- P3 Владелец (OWNER_ID): то же, что P2, плюс env-ключи и раздел «Пользователи» (инвайты, отзыв).
- P4 Ответы вендорских API и веба: текст моделей, результаты поиска DDG/Tavily, страницы `/url`.
  Не доверены: это содержимое попадает в контекст модели и в Telegram-сообщения.
- P5 Cloudflare-туннель: терминирует TLS, форвардит на панель. Доверен транспорту, не данным.

## Assets
- A1 API-ключи пользователей (OpenAI/OpenRouter/Anthropic/Gemini/Groq + агрегаторы): утечка = чужие деньги.
- A2 Диалоги, факты, настройки других пользователей: приватность.
- A3 Мастер-ключ Fernet (`data/secret.key`): компрометация = все ключи.
- A4 Целостность сервера: панель пишет только настройки; opencode-провайдер запускает CLI-процесс.
- A5 Бюджеты пользователей: чужой запрос не должен тратить чужой ключ/бюджет.

## Wanted
- W1 Обход белого списка: P1 достигает любого хендлера мимо инвайта (порядок мидлварей, парсинг /start,
  колбэки от чужих). Где: S1.
- W2 Межпользовательский доступ: P2 читает/пишет данные другого user_id (scoping в repo/panel/хендлерах). Где: S1, S2, S3.
- W3 Утечка ключа: plaintext-ключ одного пользователя виден другому, в логах или в подтверждениях. Где: S2, S3, S1.
- W4 SSRF/инъекция через свой агрегатор: base_url на localhost/внутренние метаданные, протоколы
  отличные от http(s), команды через имя. Где: S3, S4.
- W5 Подделка/подмена initData панели: неверный HMAC, повторная игра, чужой uid без белого списка. Где: S2.
- W6 Промпт-инъекция из веба: результаты автопоиска/страниц `/url` заставляют модель слить ключи
  или выполнить опасное действие (особенно через opencode-провайдер). Где: S4, S5.
- W7 Инъекция в хранилище/файлы: SQL через ORM-пути, обход путей в файлах. Где: S3, S5.

## Not wanted
- N1 DoS от чужих: мидлварь молча дропает; персональный бот, приняли риск. Source: SECURITY.md.
- N2 Уязвимости самой платформы Telegram/aiogram: апстрим. Source: SECURITY.md.
- N3 Харднинг VPS-хоста (SSH, firewall): вне кода, отдельный CIS-скилл. Source: SECURITY.md.
- N4 Эфемерность trycloudflare-URL: доступность, не безопасность. Source: README.
- N5 Дефекты в `tests/`, `scripts/`, `deploy/`: не шиппятся в прод-контейнер. Source: Dockerfile.

## Validation
- V1 Находка называет принципала (P1–P5), точный путь хендлера до операции и что принципал получает.
- V2 Межпользовательская находка показывает оба user_id и строку, где scoping отсутствует.
- V3 Утечка ключа показывает путь, где plaintext покидает хранилище (лог/сообщение/ответ API).
- V4 SSRQ-находка через base_url показывает, что пользователь контролирует URL и что бот делает
  запрос/парсит ответ без ограничений на схему/хост.
- V5 Промпт-инъекция требует полного пути: контролируемый P4 текст → контекст модели → операция
  с эффектом вне чата (расход ключа, вызов opencode, утечка данных в сообщении).

## Surfaces
### S1 Telegram-пайплайн
- paths: `bot/handlers/**`, `bot/middlewares/**`
- reached by: P1, P2, P3
- input: сообщения, колбэки, фото, голосовые, документы, команды; data-инъекция `uid` мидлварью
- invariants:
  - I1 Каждый апдейт проходит WhitelistMiddleware до хендлера; чужой — только `/start КОД`.
    Enforced: `bot/middlewares/auth.py` `WhitelistMiddleware.__call__`.
  - I2 Инвайт одноразовый; использованный код не пускает второго. Enforced: `bot/db/repo.py` `use_invite`.
  - I3 Каждое чтение/запись настроек/ключей/истории параметризовано user_id.
    Enforced: `bot/db/repo.py` (все сигнатуры), `bot/middlewares/context.py`.
- sinks: удаление чужих сообщений, FSM-состояния, спавн фоновых задач

### S2 Мини-апп-панель (HTTP)
- paths: `bot/services/panel.py`
- reached by: P2, P3 (через P5), теоретически P1
- input: initData-подписанные JSON-запросы к `/api/*`; `/internal/set-url` только с localhost
- invariants:
  - I1 Каждый `/api/*` валидирует HMAC initData и белый список до любого чтения БД.
    Enforced: `bot/services/panel.py` `Panel._user`.
  - I2 Ключи в ответах API — только маски. Enforced: `bot/services/panel.py` `handle_state` (keys_masked).
  - I3 Инвайты/отзыв — только владелец. Enforced: `handle_invite`, `handle_revoke`.
  - I4 `/internal/*` не доступен снаружи приватных диапазонов. Enforced: `_is_local`.
- sinks: запись настроек, хранение ключей, отзыв пользователей, генерация инвайтов

### S3 Ключи и агрегаторы (хранение)
- paths: `bot/services/secrets.py`, `bot/db/repo.py`, `bot/services/usercontext.py`
- reached by: P2, P3
- input: ключи и base_url агрегаторов; master-ключ из файла
- invariants:
  - I1 Ключи шифруются Fernet до записи; plaintext не логируется. Enforced: `secrets.py` `store_key`/`encrypt`.
  - I2 Каталог и провайдеры строятся только из ключей этого user_id (+ env только для OWNER).
    Enforced: `usercontext.py` `get_providers`.
- sinks: расшифровка ключей для исходящих запросов, передача в OpenAI-совместимые клиенты

### S4 Провайдерские адаптеры (исходящие)
- paths: `bot/providers/**`, `bot/services/chat_service.py`, `bot/services/stt.py`
- reached by: P2, P3 (косвенно), P4 (входящие ответы)
- input: контекст диалога (включая текст P4 из поиска/страниц), tool-вызовы web_search
- invariants:
  - I1 Tool-цикл ограничен SEARCH_BUDGET=2 и не выполняет ничего, кроме web_search.
    Enforced: `chat_service.py` (цикл инструмента).
  - I2 opencode-провайдер запускается без `--auto`, argv без shell. Enforced: `opencode_provider.py`.
- sinks: HTTP к вендорам с ключами, subprocess `opencode run`, вывод модели в Telegram

### S5 Веб-поиск и чтение страниц
- paths: `bot/services/websearch.py`, `bot/services/balance.py` (openrouter credits), `bot/handlers/media.py` (/url)
- reached by: P2, P3, P4 (контент ответов)
- input: запросы модели, произвольные URL от пользователя, HTML чужих страниц
- invariants:
  - I1 `/url` и web_search не ходят в приватные диапазоны/localhost (SSRF-граница). Заметка: на момент
    аудита явной проверки хоста НЕТ — это открытый вопрос для ревью.
  - I2 Tavily-премиум — только владелец. Enforced: `websearch.py` `web_search(owner=...)`.
- sinks: исходящие HTTP с UA, парсинг HTML регулярками, контент в контекст модели

## Global invariants
- G1 Никакой принципал не получает plaintext-ключ другого пользователя. Enforced: маскирование `secrets.mask` на всех отображениях.
- G2 env-ключи владельца не используются запросами других пользователей. Enforced: `usercontext.get_providers`.
- G3 Панель не исполняет код: только чтение/запись настроек и ключей. Enforced: список маршрутов `Panel.make_app`.
