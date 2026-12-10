#!/usr/bin/env bash
# Start the MigrateOS web app for development:
#   Django API on http://127.0.0.1:${MIGRATEOS_API_PORT:-8765}  and  React (Vite) on http://localhost:${MIGRATEOS_WEB_PORT:-5180}
# Secrets and settings come from .env (see .env.example) or this shell's environment; the shell wins.
set -euo pipefail
cd "$(dirname "$0")"
if [ -f .env ]; then
  while IFS='=' read -r key value; do                       # KEY=value lines; comments and blanks skipped
    [[ "$key" =~ ^[A-Z_][A-Z0-9_]*$ ]] || continue
    [ -n "${!key:-}" ] || export "$key=$value"
  done < .env
fi
PORT="${MIGRATEOS_API_PORT:-8765}"
export MIGRATEOS_WEB_PORT="${MIGRATEOS_WEB_PORT:-5180}"
PY=engine/.venv/bin/python
if [ ! -x "$PY" ]; then
  python3 -m venv engine/.venv
  engine/.venv/bin/pip install -q pytest "django>=4.2,<5"
fi
[ -d web/node_modules ] || (cd web && npm install --no-audit --no-fund)
(cd server && "../$PY" manage.py runserver "127.0.0.1:$PORT") &
API=$!
trap 'kill $API 2>/dev/null' EXIT
cd web && MIGRATEOS_API_PORT="$PORT" npm run dev
