#!/usr/bin/env bash
# Run each corrected Spring test suite on a fresh local PostgreSQL cluster.
set -euo pipefail
cd "$(dirname "$0")/../.."
if [[ $# -gt 1 || ($# == 1 && $1 != -o) || $EUID == 0 ]]; then
  echo "Use a non-root test account. The only supported option is -o for cached dependencies." >&2
  exit 2
fi
if [[ -n "${PG_BINDIR:-}" ]]; then export PATH="$PG_BINDIR:$PATH"; fi
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

for variant in brownfield policy-only policy-and-expiry; do
  python3 scenarios/analytics-v2/build.py "$variant" "$work/$variant"
  env -i HOME="$HOME" PATH="$PATH" LANG=C.UTF-8 PG_BINDIR="${PG_BINDIR:-}" bash tools/with-postgres.sh bash -euc '
    # Give Flyway an empty database owned by an unprivileged application role.
    url=${WORKFLOW_DB_URL#jdbc:}
    psql "$url" -U "$WORKFLOW_DB_MIGRATION_USER" -v ON_ERROR_STOP=1 -q \
      -c "CREATE ROLE shortener LOGIN" -c "CREATE DATABASE shortener OWNER shortener"
    export SHORTENER_DB_URL="${WORKFLOW_DB_URL%/*}/shortener" SHORTENER_DB_USER=shortener
    mvn -B --no-transfer-progress -f "$1" "${@:2}" verify
  ' bash "$work/$variant/shortener/pom.xml" "$@"
  python3 - "$work/$variant/shortener/target/surefire-reports" "$variant" <<'PY'
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

reports = [ET.parse(f).getroot() for f in Path(sys.argv[1]).glob("TEST-*.xml")]
required = {"headPreservesRedirectHeadersButOnlyGetCounts", "storesReferrerHostOnly"}
if sys.argv[2] == "policy-and-expiry":
    required.add("expiredLinkIsGoneOnRedirectVisibleOnGetAndRecordsNoClick")
ran = {case.get("name") for suite in reports for case in suite.findall("testcase")}
if (required - ran or not reports or any(int(suite.get("tests")) < 1 or
        any(int(suite.get(k)) for k in ("skipped", "failures", "errors")) for suite in reports)):
    sys.exit("Missing, failed or skipped Spring tests. Check the PostgreSQL and Maven settings.")
PY
  echo "$variant passed"
done
