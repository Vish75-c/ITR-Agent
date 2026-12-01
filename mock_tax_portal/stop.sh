#!/usr/bin/env bash
# Stop the TaxDesk (mock) portal started by start.sh.
cd "$(dirname "$0")"
for name in api web; do
  pidfile=".run/$name.pid"
  if [ -f "$pidfile" ]; then
    pid=$(cat "$pidfile")
    pkill -P "$pid" 2>/dev/null; kill "$pid" 2>/dev/null && echo "stopped $name ($pid)"
    rm -f "$pidfile"
  fi
done
