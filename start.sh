#!/usr/bin/env bash
# Start everything for the AIS Fetch Agent:
#   mock portal (React :8300 + Flask API :8301), Django API (:8000), worker, staff app (:5173).
# First run also sets things up: Python venvs, npm packages, the PostgreSQL database,
# secrets in backend/.env, migrations and the test taxpayers. Safe to run again.
#
#   ./start.sh            start (or report what is already running)
#   ./stop.sh             stop everything
#   ./test.sh             run all tests
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
RUN="$ROOT/.run"
mkdir -p "$RUN"
cd "$ROOT"

say()  { printf '\033[1m%s\033[0m\n' "$*"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
die()  { printf '  \033[31m✗\033[0m %s\n' "$*" >&2; exit 1; }

alive() { [ -f "$RUN/$1.pid" ] && kill -0 "$(cat "$RUN/$1.pid")" 2>/dev/null; }

wait_for() {  # wait_for <name> <url> <seconds>
  local name=$1 url=$2 secs=${3:-30}
  for _ in $(seq 1 $((secs * 4))); do
    curl -s -o /dev/null --max-time 1 "$url" && { ok "$name ready: $url"; return 0; }
    sleep 0.25
  done
  die "$name did not answer at $url (log: .run/$name.log)"
}

start_bg() {  # start_bg <name> <dir> <command...>
  local name=$1 dir=$2; shift 2
  if alive "$name"; then ok "$name already running (pid $(cat "$RUN/$name.pid"))"; return 0; fi
  # exec: the saved pid is the real process (so stop.sh can wait for it), and nothing here
  # keeps this terminal's output open.
  ( cd "$dir" || exit 1; PYTHONUNBUFFERED=1 exec nohup "$@" > "$RUN/$name.log" 2>&1 < /dev/null ) &
  echo $! > "$RUN/$name.pid"
}

# ------------------------------------------------------------------ checks
say "Checking tools"
command -v python3 >/dev/null || die "python3 not found"
command -v npm >/dev/null || die "npm not found (install Node.js)"
command -v pg_isready >/dev/null || die "PostgreSQL client tools not found (brew install postgresql@17)"
pg_isready -q || die "PostgreSQL is not running (brew services start postgresql@17)"
ok "python3, npm, PostgreSQL"

# ------------------------------------------------------------------- setup
say "Setting up (only what is missing)"
if [ ! -x backend/.venv/bin/python ]; then
  python3 -m venv backend/.venv
  backend/.venv/bin/pip install -q -r backend/requirements.txt
  backend/.venv/bin/python -m playwright install chromium
  ok "backend venv + Chromium"
fi
# The CAPTCHA reader (ddddocr) needs Python 3.12: onnxruntime does not install on newer Pythons.
if [ ! -x backend/.venv-captcha/bin/python ]; then
  if command -v python3.12 >/dev/null; then
    python3.12 -m venv backend/.venv-captcha \
      && backend/.venv-captcha/bin/pip install -q -r backend/requirements-captcha.txt \
      && ok "CAPTCHA reader (ddddocr) venv" \
      || { rm -rf backend/.venv-captcha; echo "  ! ddddocr did not install; live CAPTCHAs will go to a person"; }
  else
    echo "  ! python3.12 not found (brew install python@3.12); live CAPTCHAs will go to a person"
  fi
fi
[ -d frontend/node_modules ] || { (cd frontend && npm install --silent); ok "staff app packages"; }

if [ ! -f backend/.env ]; then
  DJ=$(backend/.venv/bin/python -c "import secrets; print(secrets.token_urlsafe(50))")
  FK=$(backend/.venv/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
  cat > backend/.env <<EOF
# Local secrets - never commit this file.
DJANGO_SECRET_KEY=$DJ
DJANGO_DEBUG=1
# Encrypts stored portal passwords (Fernet). Losing it means re-entering every password.
TAX_FETCH_FERNET_KEY=$FK
PGDATABASE=itr_agent
TAX_PORTAL_URL=http://localhost:8300
TAX_FETCH_CAPTCHA_MODE=test
TAX_FETCH_LLM=auto
# llm: Claude chooses every move to AIS / View Filed Returns; fixed: known menu clicks
TAX_FETCH_NAVIGATION=llm
# 1 = every customer needs recorded consent (required for real taxpayers, DPDP Act 2023)
TAX_FETCH_REQUIRE_CONSENT=0
EOF
  chmod 600 backend/.env
  ok "created backend/.env with new secrets"
fi

DB=$(grep -E '^PGDATABASE=' backend/.env | cut -d= -f2); DB=${DB:-itr_agent}
if ! psql -d postgres -Atc "select 1 from pg_database where datname='$DB'" | grep -q 1; then
  createdb "$DB"; ok "created database $DB"
fi
(cd backend && .venv/bin/python manage.py migrate --noinput > "$RUN/migrate.log" 2>&1) || die "migrations failed (see .run/migrate.log)"
ok "database $DB migrated"

if ! (cd backend && .venv/bin/python manage.py shell -c \
      "from django.contrib.auth import get_user_model as U; import sys; sys.exit(0 if U().objects.filter(username='staff').exists() else 1)" \
      >/dev/null 2>&1); then
  PW=${ITR_STAFF_PASSWORD:-$(backend/.venv/bin/python -c "import secrets; print(secrets.token_urlsafe(9))")}
  (cd backend && .venv/bin/python manage.py seed_tax_customers --staff-user staff --staff-password "$PW" > "$RUN/seed.log")
  ( umask 077; echo "$PW" > "$RUN/staff_password" )
  ok "test taxpayers loaded; staff user 'staff' created (password saved in .run/staff_password)"
else
  # Already set up: do NOT re-seed the mock taxpayers (so deleting them stays deleted).
  ok "staff user 'staff' exists"
fi

# ------------------------------------------------------------------- start
say "Starting"
"$ROOT/mock_tax_portal/start.sh" > "$RUN/portal-start.log" 2>&1 || die "mock portal failed (see .run/portal-start.log)"
wait_for portal http://localhost:8300/login 40
start_bg django backend .venv/bin/python manage.py runserver 127.0.0.1:8000 --noreload
wait_for django http://127.0.0.1:8000/api/auth/session/ 30
# TAX_FETCH_WORKER from the shell, else backend/.env, else local. Use docker for live-portal
# runs: AIS refuses headless Chrome (every ais_access failure, runs 122-136, was headless).
WORKER=${TAX_FETCH_WORKER:-$(grep -E '^TAX_FETCH_WORKER=' backend/.env | cut -d= -f2)}
if [ "${WORKER:-local}" = docker ]; then
  # Run the worker in a container (non-headless Chromium on Xvfb, so AIS downloads work
  # with no window). See docker/README.md; Docker and the Postgres user must be set up first.
  command -v docker >/dev/null || die "TAX_FETCH_WORKER=docker but Docker is not installed (see docker/README.md)"
  say "Starting the worker in Docker"
  ( cd "$ROOT" && docker compose up -d --build worker ) > "$RUN/worker-docker.log" 2>&1 \
    || die "docker compose up failed (see .run/worker-docker.log)"
  ok "worker container running (docker compose logs -f worker)"
else
  start_bg worker backend .venv/bin/python manage.py run_tax_fetch
  sleep 1; alive worker && ok "worker watching the queue (log: .run/worker.log)" || die "worker exited (see .run/worker.log)"
fi
start_bg app frontend npx vite
wait_for app http://localhost:5173/ 40

LLM=$(grep -E '^TAX_FETCH_LLM=' backend/.env | cut -d= -f2)
say "Ready"
cat <<EOF
  Staff app      http://localhost:5173        sign in as: staff$( [ -f "$RUN/staff_password" ] && echo " / $(cat "$RUN/staff_password")" )
  Mock portal    http://localhost:8300/login  any test PAN, password Test@1234
  Django API     http://127.0.0.1:8000/api/tax-fetch/   (admin: /admin/)
  LLM fallback   TAX_FETCH_LLM=${LLM:-auto} (auto: Groq if GROQ_API_KEY is set, else the Claude API, else Claude Code CLI)
  Logs           .run/*.log            Stop with ./stop.sh
EOF
