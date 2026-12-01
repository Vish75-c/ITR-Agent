#!/usr/bin/env bash
# Stop everything started by ./start.sh.
ROOT="$(cd "$(dirname "$0")" && pwd)"
RUN="$ROOT/.run"

stop() {  # stop <name> [seconds to wait] [children: yes|no]
  local f="$RUN/$1.pid" wait=${2:-5} children=${3:-yes}
  [ -f "$f" ] || return 0
  local pid; pid=$(cat "$f")
  if kill -0 "$pid" 2>/dev/null; then
    [ "$children" = yes ] && pkill -TERM -P "$pid" 2>/dev/null   # e.g. npx -> vite
    kill -TERM "$pid" 2>/dev/null
    for _ in $(seq 1 $((wait * 4))); do kill -0 "$pid" 2>/dev/null || break; sleep 0.25; done
    kill -0 "$pid" 2>/dev/null && kill -KILL "$pid" 2>/dev/null
    echo "  stopped $1 ($pid)"
  fi
  rm -f "$f"
}

# The worker first (it finishes the run in progress, up to 30 s), so no run is cut off.
# Its children are Playwright's browser: leave them to the worker, which closes them itself.
# A Docker worker (TAX_FETCH_WORKER=docker) is stopped gracefully via compose.
if command -v docker >/dev/null 2>&1 && \
   [ -n "$(cd "$ROOT" && docker compose ps -q worker 2>/dev/null)" ]; then
  echo "  stopping the docker worker (finishing any run in progress)…"
  ( cd "$ROOT" && docker compose stop -t 40 worker ) >/dev/null 2>&1 || true
fi
stop worker 30 no
stop app
stop django
"$ROOT/mock_tax_portal/stop.sh" | sed 's/^/  portal: /'
echo "All stopped."
