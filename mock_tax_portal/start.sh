#!/usr/bin/env bash
# Start the TaxDesk (mock) portal: Flask API on :8301 and React app on :8300.
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$(pwd)"
mkdir -p "$ROOT/.run"

[ -f .env ] || cp .env.example .env

if [ ! -d backend/.venv ]; then
  python3 -m venv backend/.venv
  backend/.venv/bin/pip install -q -r backend/requirements.txt
fi
[ -f backend/data/taxpayers.json ] || backend/.venv/bin/python backend/scripts/generate_data.py
[ -d frontend/node_modules ] || (cd frontend && npm install)

alive() { [ -f "$ROOT/.run/$1.pid" ] && kill -0 "$(cat "$ROOT/.run/$1.pid")" 2>/dev/null; }
# exec: the saved pid is the real process, and nothing keeps the caller's output open.
if alive api; then echo "API already running"; else
  ( cd "$ROOT/backend" || exit 1; exec nohup .venv/bin/python app.py > "$ROOT/.run/api.log" 2>&1 < /dev/null ) &
  echo $! > "$ROOT/.run/api.pid"
fi
if alive web; then echo "Web already running"; else
  ( cd "$ROOT/frontend" || exit 1; exec nohup npx vite > "$ROOT/.run/web.log" 2>&1 < /dev/null ) &
  echo $! > "$ROOT/.run/web.pid"
fi
cd "$ROOT"

echo "API  → http://127.0.0.1:8301  (log: .run/api.log)"
echo "Web  → http://localhost:8300/login  (log: .run/web.log)"
echo "Stop with ./stop.sh"
