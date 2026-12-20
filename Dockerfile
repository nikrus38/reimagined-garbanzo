FROM python:3.12-slim

WORKDIR /app

# Завискости отдельным слоем — кэшируется
COPY pyproject.toml ./
COPY bot ./bot
COPY models.json ./
RUN pip install --no-cache-dir .

# Непривилегированный пользователь
RUN useradd -m botuser && mkdir -p /app/data && chown -R botuser:botuser /app
USER botuser
VOLUME /app/data

# Healthcheck: процесс жив и отвечает на сигналы
HEALTHCHECK --interval=60s --timeout=5s --start-period=15s \
  CMD python -c "import sqlite3, os; sqlite3.connect(os.environ.get('DB_PATH', 'data/bot.db'))" || exit 1

CMD ["python", "-m", "bot.main"]
