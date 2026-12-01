#!/usr/bin/env bash
# Run every test suite. Starts the system first (./start.sh) because the agent,
# worker and browser tests drive the running mock portal and staff app.
#
#   ./test.sh            everything
#   ./test.sh --no-e2e   skip the staff-app browser test (it creates real runs in the dev DB)
set -uo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
E2E=1; [ "${1:-}" = "--no-e2e" ] && E2E=0

results=()
run() {  # run <label> <command...>
  local label=$1; shift
  printf '\n\033[1m▶ %s\033[0m\n' "$label"
  local out; out=$("$@" 2>&1); local code=$?
  echo "$out" | tail -4
  local summary; summary=$(echo "$out" | grep -E "passed|failed|ℹ (pass|fail) |✓ built|error" | tail -2 | tr '\n' ' ')
  results+=("$( [ $code -eq 0 ] && echo "PASS" || echo "FAIL" )  $label  ${summary}")
  return $code
}

./start.sh > .run/test-start.log 2>&1 || { echo "start.sh failed, see .run/test-start.log"; exit 1; }

run "Mock portal API (Flask)"            bash -c "cd mock_tax_portal/backend && .venv/bin/python -m pytest -q tests"
run "Mock portal frontend builds"        bash -c 'd=$(mktemp -d); cd mock_tax_portal/frontend && npx vite build --outDir "$d" --emptyOutDir; c=$?; rm -rf "$d"; exit $c'
run "Staff app unit tests (node)"        bash -c "cd frontend && npm test --silent"
run "Staff app builds"                   bash -c 'd=$(mktemp -d); cd frontend && npx vite build --outDir "$d" --emptyOutDir; c=$?; rm -rf "$d"; exit $c'
run "Agent, worker and API (pytest)"     bash -c "cd backend && .venv/bin/python -m pytest -q"
if [ $E2E -eq 1 ]; then
  run "Staff app in a browser (e2e)"     backend/.venv/bin/python -m pytest -q -p no:django e2e
fi

printf '\n\033[1mSummary\033[0m\n'
fail=0
for r in "${results[@]}"; do
  case $r in PASS*) printf '  \033[32m%s\033[0m\n' "$r";; *) printf '  \033[31m%s\033[0m\n' "$r"; fail=1;; esac
done
exit $fail
