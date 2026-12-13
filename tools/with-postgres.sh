#!/usr/bin/env bash
# Run a command against a throwaway local PostgreSQL cluster.
#
#   bash tools/with-postgres.sh <command> [args...]
#
# If WORKFLOW_DB_URL is already set (CI service container, or your own database),
# the command runs unchanged. Otherwise this starts a private cluster in a temporary
# directory, bound to 127.0.0.1 on a free port with trust authentication, exports
# WORKFLOW_DB_URL / WORKFLOW_DB_USER, runs the command, then stops and deletes the
# cluster. Nothing outside the temporary directory is touched.
set -euo pipefail

if [[ -n "${WORKFLOW_DB_URL:-}" ]]; then
  exec "$@"
fi

bindir=${PG_BINDIR:-}
if [[ -n "$bindir" ]]; then
  [[ -x "$bindir/initdb" ]] || { echo "Invalid PG_BINDIR. Expected initdb in the selected directory." >&2; exit 3; }
else
  for candidate in /usr/lib/postgresql/*/bin; do
    if [[ -x "$candidate/initdb" ]]; then bindir="$candidate"; fi
  done
fi
if [[ -z "$bindir" ]]; then
  command -v initdb >/dev/null 2>&1 && bindir=$(dirname "$(command -v initdb)")
fi
if [[ -z "$bindir" ]]; then
  echo "with-postgres: PostgreSQL server binaries (initdb, pg_ctl) not found; set PG_BINDIR or WORKFLOW_DB_URL" >&2
  exit 3
fi

# PostgreSQL refuses to run as root. In a root container run the server as the
# 'postgres' account (created by the distribution package) and keep files there.
as_server=()
if [[ "$(id -u)" == "0" ]]; then
  if ! id postgres >/dev/null 2>&1; then
    echo "with-postgres: running as root and no 'postgres' user exists" >&2
    exit 3
  fi
  as_server=(runuser -u postgres --)
fi

dir=$(mktemp -d /tmp/workflow-pg.XXXXXX)
chmod 700 "$dir"
[[ ${#as_server[@]} -gt 0 ]] && chown postgres "$dir"
port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')

cleanup() {
  "${as_server[@]}" "$bindir/pg_ctl" -D "$dir/data" -m immediate stop >/dev/null 2>&1 || true
  rm -rf "$dir"
}
trap cleanup EXIT

"${as_server[@]}" "$bindir/initdb" -D "$dir/data" -U workflow --auth=trust -E UTF8 --no-locale >"$dir/initdb.log" 2>&1 \
  || { cat "$dir/initdb.log" >&2; exit 3; }
"${as_server[@]}" "$bindir/pg_ctl" -D "$dir/data" -l "$dir/server.log" -w \
  -o "-c listen_addresses=127.0.0.1 -c port=$port -c unix_socket_directories=$dir -c fsync=off" start >/dev/null \
  || { cat "$dir/server.log" >&2; exit 3; }
"$bindir/createdb" -h 127.0.0.1 -p "$port" -U workflow workflow

# The schema owner (workflow) runs migrations; the engine and tests connect as a restricted role that
# owns nothing and holds only select/insert/update (V6__runtime_role.sql). Local demo: trust auth on loopback.
# PostgreSQL 14 grants schema creation to every role by default. Match the newer default
# only in our disposable workflow database. V6 still checks effective privileges.
psql=("$bindir/psql" -X -v ON_ERROR_STOP=1 -Atq -h 127.0.0.1 -p "$port" -U workflow -d workflow)
"${psql[@]}" -c "REVOKE CREATE ON SCHEMA public FROM PUBLIC" \
  -c "CREATE ROLE workflow_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE"
[[ $("${psql[@]}" -c "SELECT has_schema_privilege('workflow_runtime','public','CREATE')") == f ]] || {
  echo "Unexpected schema creation privilege on the temporary workflow role." >&2
  exit 3
}
export WORKFLOW_DB_URL="jdbc:postgresql://127.0.0.1:$port/workflow"
export WORKFLOW_DB_MIGRATION_USER=workflow
export WORKFLOW_DB_MIGRATION_PASSWORD=""
export WORKFLOW_DB_RUNTIME_ROLE=workflow_runtime
export WORKFLOW_DB_USER=workflow_runtime
export WORKFLOW_DB_PASSWORD=""
set +e
"$@"
status=$?
set -e
exit $status
