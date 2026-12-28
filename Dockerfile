FROM python:3.12-slim

WORKDIR /app

# Шрифт с кириллицей для рендера ответа в картинку (Pillow)
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

# Завискости отдельным слоем — кэшируется
COPY pyproject.toml ./
COPY bot ./bot
COPY models.json ./
RUN pip install --no-cache-dir .

# Непривилегированный пользователь с фиксированным uid (том data/ на хосте
# даём этому же владельцу: chown 1000:1000)
RUN useradd -m -u 1000 botuser && mkdir -p /app/data && chown -R botuser:botuser /app
USER botuser
VOLUME /app/data

# Healthcheck: процесс жив и отвечает на сигналы
HEALTHCHECK --interval=60s --timeout=5s --start-period=15s \
  CMD python -c "import sqlite3, os; sqlite3.connect(os.environ.get('DB_PATH', 'data/bot.db'))" || exit 1

CMD ["python", "-m", "bot.main"]
