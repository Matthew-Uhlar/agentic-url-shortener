#!/usr/bin/env bash
# PostgreSQL container only. The entrypoint starts as root, then invokes this
# file again as postgres during initialization of its empty in-memory cluster.
if [[ $EUID == 0 && ${1-} == bootstrap ]]; then
  set -euo pipefail
  umask 077
  token() { od -An -N 32 -tx1 /dev/urandom | tr -d ' \n'; }
  POSTGRES_PASSWORD=$(token)
  export POSTGRES_PASSWORD
  token > /run/shortener-key/password
  chown postgres:10001 /run/shortener-key/password
  chmod 0440 /run/shortener-key/password
  exec /usr/local/bin/docker-entrypoint.sh postgres
fi

if [[ $(id -un) != postgres ]]; then
  echo "This script runs only inside the disposable PostgreSQL container." >&2
  exit 1
fi
psql -X --username postgres --dbname postgres --set ON_ERROR_STOP=1 <<SQL
CREATE ROLE shortener LOGIN PASSWORD '$(cat /run/shortener-key/password)';
CREATE DATABASE shortener OWNER shortener;
SQL
