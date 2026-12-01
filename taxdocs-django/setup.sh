#!/bin/bash
# One-time setup: Python environment + dependencies.
set -e
cd "$(dirname "$0")"
PY=$(command -v python3.12 || command -v python3.13 || command -v python3)
echo "Using $PY"
"$PY" -m venv .venv
.venv/bin/pip install --upgrade pip -q
.venv/bin/pip install -r requirements.txt -q
# Google Chrome is used when installed; this is the fallback browser.
if [ ! -d "/Applications/Google Chrome.app" ]; then
  .venv/bin/python -m playwright install chromium
fi
.venv/bin/python manage.py migrate --noinput
echo "Setup complete. Double-click start.command to run TaxDocs."
