#!/usr/bin/env bash
# Start a virtual screen, then hand the process over to the tax-fetch worker.
#   Xvfb gives Chromium a display so it runs non-headless with no real monitor.
#   `exec` makes the worker the signalled process, so `docker stop` (SIGTERM) reaches the
#   worker's own handler and it finishes the run in progress before exiting.
set -euo pipefail

DISPLAY_NUM="${DISPLAY:-:99}"
SCREEN="${XVFB_SCREEN:-1440x900x24}"
lock="/tmp/.X${DISPLAY_NUM#:}-lock"

# `docker compose restart` reuses the container's /tmp, so a lock from the previous Xvfb can
# linger and make the new Xvfb refuse to start ("remove /tmp/.X99-lock"). Clear a stale lock
# (no Xvfb is running yet in this fresh process) before starting.
rm -f "$lock"

echo "[entrypoint] starting Xvfb on ${DISPLAY_NUM} (${SCREEN})"
Xvfb "${DISPLAY_NUM}" -screen 0 "${SCREEN}" -nolisten tcp -ac &

# Wait until the display is accepting connections (lock file + xdpyinfo).
for _ in $(seq 1 40); do
  if [ -e "$lock" ] && xdpyinfo -display "$DISPLAY_NUM" >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

export DISPLAY="$DISPLAY_NUM"
echo "[entrypoint] DISPLAY=$DISPLAY ready; starting the worker"

exec python manage.py run_tax_fetch "$@"
