#!/bin/bash
# Double-click in Finder to start TaxDocs. Close this Terminal window to stop it.
cd "$(dirname "$0")"
PORT="${TAXDOCS_PORT:-8765}"
URL="http://127.0.0.1:$PORT/"
[ -x .venv/bin/python ] || ./setup.sh || exit 1
if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Port $PORT is already in use (TaxDocs may already be running). Opening $URL"
  open "$URL"; exit 0
fi
.venv/bin/python manage.py migrate --noinput >/dev/null
(sleep 2 && open "$URL") &
echo "TaxDocs is running at $URL  (close this window to stop)"
exec .venv/bin/python manage.py runserver "127.0.0.1:$PORT" --noreload
