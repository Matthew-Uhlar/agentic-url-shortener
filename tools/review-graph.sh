#!/usr/bin/env bash
# Run only the selected integration tests. Never accept a service database.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
[[ $# == 0 && $EUID != 0 && $(uname -sm) == "Linux x86_64" ]] || {
  echo 'Use a dedicated, non-root Linux x86-64 account.' >&2
  exit 2
}
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64
export PATH="$JAVA_HOME/bin:$PATH"
export WORKFLOW_REAL_VERIFIER_ROOT="$PWD"
export JAVA_TOOL_OPTIONS="-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -XX:TieredStopAtLevel=1"
checks=OfflinePlannerGraphTest,RealVerifierTest
for helper in runner/verify-candidate runner/check-candidate runner/run-contract; do
  [[ -x $helper ]] || { echo "Missing executable bit on $helper. Extract with a Linux archive tool." >&2; exit 2; }
done
# Use a single JVM so the real verifier has room under its process cap.
env -i HOME="$HOME" PATH="$PATH" LANG=C.UTF-8 PG_BINDIR="${PG_BINDIR:-}" \
  JAVA_HOME="$JAVA_HOME" JAVA_TOOL_OPTIONS="$JAVA_TOOL_OPTIONS" \
  WORKFLOW_REAL_VERIFIER_ROOT="$WORKFLOW_REAL_VERIFIER_ROOT" \
  bash tools/with-postgres.sh bash -ec '
  cd workflow
  mvn -o -B -DforkCount=0 "-Dtest=$1" test
' _ "$checks"
python3 - "$checks" <<'PY'
import json, sys
from pathlib import Path
from xml.etree import ElementTree
target = Path("workflow/target")
for test in sys.argv[1].split(","):
    report = target / "surefire-reports" / ("TEST-dev.shortener.workflow." + test + ".xml")
    suite = ElementTree.parse(report).getroot()
    if int(suite.get("tests")) < 1 or any(int(suite.get(k)) for k in ("failures", "errors", "skipped")):
        sys.exit("Incomplete test: " + test)
    print("PASS", test)
files = ["offline-planner-graph.json"]
for name in files:
    report = target / name
    json.loads(report.read_text("utf-8"))
    print("Inspect", report)
PY
