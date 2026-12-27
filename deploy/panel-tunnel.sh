#!/usr/bin/env bash
# Публичный HTTPS-URL для мини-аппа «Панель» без домена и аккаунта:
# cloudflared quick tunnel -> бот сам обновляет кнопку меню через /internal/set-url.
# Internal-токен берётся с панели через /internal/token (только изнутри Docker-сети).
set -u
BOT_LOCAL="http://127.0.0.1:8080"

get_token() {
  curl -fsS "$BOT_LOCAL/internal/token" 2>/dev/null | sed 's/.*"token": *"\([^"]*\)".*/\1/'
}

while true; do
  # сначала получаем токен от живого процесса бота
  TOKEN=""
  for i in $(seq 1 20); do
    TOKEN=$(get_token)
    if [ -n "$TOKEN" ] && [ "$TOKEN" != "" ]; then break; fi
    sleep 3
  done
  if [ -z "$TOKEN" ]; then
    echo "[panel] internal-токен не получен, перезапуск через 5с"
    sleep 5
    continue
  fi
  echo "[panel] internal-токен получен (len=${#TOKEN})"

  cloudflared tunnel --url "$BOT_LOCAL" 2>&1 | while IFS= read -r line; do
    echo "$line"
    U=$(echo "$line" | grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' | head -1)
    if [ -n "$U" ]; then
      i=0
      while [ $i -lt 10 ]; do
        if curl -fsS -H "Authorization: Bearer $TOKEN" \
            "$BOT_LOCAL/internal/set-url?url=$U" >/dev/null; then
          echo "[panel] кнопка меню обновлена -> $U"
          break
        fi
        i=$((i+1)); sleep 3
      done
    fi
  done
  echo "[panel] туннель упал, перезапуск через 5с"
  sleep 5
done
