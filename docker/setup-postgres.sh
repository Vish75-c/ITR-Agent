#!/usr/bin/env bash
# Give the Docker worker its own password-protected PostgreSQL login.
#
# The dev database today uses "trust" auth on localhost only: a container cannot reach it, and
# opening it to the network as-is would let anyone in. This adds ONE role, limited to the
# tax-fetch database and reachable only from Docker's private subnet, with a password.
#
# Review before running: it edits postgresql.conf / pg_hba.conf (keeping a one-time .itr-bak
# backup of each) and offers to restart PostgreSQL. It is idempotent — safe to run again.
#
#   ./docker/setup-postgres.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

DB="${PGDATABASE:-itr_agent}"
ROLE="${DOCKER_PG_USER:-itr_agent}"
SUBNET="${DOCKER_PG_SUBNET:-172.16.0.0/12}"     # Docker's default bridge range
ENV_OUT="$ROOT/docker/.env.docker"

command -v psql >/dev/null || { echo "psql not found (brew install postgresql@17)" >&2; exit 1; }
pg_isready -q || { echo "PostgreSQL is not running (brew services start postgresql@17)" >&2; exit 1; }

HBA=$(psql -d postgres -Atc "show hba_file;")
CONF=$(psql -d postgres -Atc "show config_file;")
PW="${DOCKER_PG_PASSWORD:-$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')}"

echo "Database : $DB"
echo "Role     : $ROLE (new, password-protected, scram-sha-256)"
echo "Reachable from : $SUBNET (Docker subnet only)"
echo "config_file    : $CONF"
echo "hba_file       : $HBA"
echo

# 1. Role + privileges (idempotent). Only DML is needed at run time — migrations run on the
#    host via start.sh, so the role does not need to own the tables.
psql -d postgres -v ON_ERROR_STOP=1 <<SQL
DO \$\$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '$ROLE') THEN
    CREATE ROLE "$ROLE" LOGIN PASSWORD '$PW';
  ELSE
    ALTER ROLE "$ROLE" LOGIN PASSWORD '$PW';
  END IF;
END
\$\$;
GRANT ALL PRIVILEGES ON DATABASE "$DB" TO "$ROLE";
SQL
psql -d "$DB" -v ON_ERROR_STOP=1 <<SQL
GRANT USAGE ON SCHEMA public TO "$ROLE";
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO "$ROLE";
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO "$ROLE";
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO "$ROLE";
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO "$ROLE";
SQL
echo "✓ role $ROLE ready with access to $DB"

# 2. listen_addresses so the container can reach PostgreSQL (restricted by pg_hba, step 3).
if ! psql -d postgres -Atc "show listen_addresses;" | grep -qx '*'; then
  [ -f "$CONF.itr-bak" ] || cp "$CONF" "$CONF.itr-bak"
  if grep -qE "^[#[:space:]]*listen_addresses" "$CONF"; then
    sed -i '' -E "s|^[#[:space:]]*listen_addresses.*|listen_addresses = '*'|" "$CONF"
  else
    printf "\nlisten_addresses = '*'\n" >> "$CONF"
  fi
  echo "✓ listen_addresses = '*'  (access still limited by pg_hba below)"
  NEED_RESTART=1
else
  echo "✓ listen_addresses already '*'"
  NEED_RESTART=0
fi

# 3. pg_hba: this role, this db, Docker subnet only, password required.
if ! grep -qE "^[[:space:]]*host[[:space:]]+$DB[[:space:]]+$ROLE[[:space:]]+$SUBNET" "$HBA"; then
  [ -f "$HBA.itr-bak" ] || cp "$HBA" "$HBA.itr-bak"
  printf "\n# ITR-Agent Docker worker (added by docker/setup-postgres.sh)\nhost    %s    %s    %s    scram-sha-256\n" \
    "$DB" "$ROLE" "$SUBNET" >> "$HBA"
  echo "✓ pg_hba rule added"
else
  echo "✓ pg_hba rule already present"
fi

# 4. Container env file (git-ignored, 0600).
( umask 077
  cat > "$ENV_OUT" <<ENV
# Container-only PostgreSQL login for the Docker worker (created by docker/setup-postgres.sh).
# Do NOT copy these into backend/.env — the host stack uses trust auth over the local socket.
PGUSER=$ROLE
PGPASSWORD=$PW
PGDATABASE=$DB
ENV
)
echo "✓ wrote $ENV_OUT"

echo
if [ "$NEED_RESTART" = 1 ]; then
  echo "PostgreSQL must RESTART to pick up listen_addresses (this briefly stops the host stack)."
  read -r -p "Restart postgresql@17 now with brew? [y/N] " ans
  case "${ans:-N}" in
    y|Y) brew services restart postgresql@17; echo "✓ restarted" ;;
    *)   echo "Skipped. Run later:  brew services restart postgresql@17" ;;
  esac
else
  echo "Reloading pg_hba (no restart needed)…"
  psql -d postgres -Atc "select pg_reload_conf();" >/dev/null && echo "✓ reloaded"
fi
