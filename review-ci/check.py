"""Run fast intake checks, database-backed exercises and bounded defensive review."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from xml.etree import ElementTree

from audit import inspect

ROOT = Path(__file__).resolve().parents[1]
FOCUSED = ("ContractsTest", "TaskOrderTest", "PolicyTest", "SourceReviewTest")
GRAPH = ("OfflinePlannerGraphTest", "RealVerifierTest")
VARIANTS = ("brownfield", "policy-only", "policy-and-expiry")


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def run(*args, timeout=300):
    task = subprocess.run(args, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          stdin=subprocess.DEVNULL, timeout=timeout)
    # A failing test may include a local path, a request or a synthetic token.
    if task.returncode:
        hints = (
            (b"already holds incompatible schema", "Check temporary database schema permissions."),
            (b"offline mode", "Check the Maven cache for missing dependencies."),
            (b"unable to create native thread", "Check the worker's process budget."),
            (b"isolation launcher blocked", "Check worker isolation prerequisites."),
            (b"V6__runtime_role.sql", "Check database role creation before migration V6."),
            (b"futex_waitv", "Check libseccomp support."),
        )
        hint = next((msg for marker, msg in hints if marker in task.stdout),
                    "Repeat the documented step locally for details.")
        label = args[1] if args[0] == "bash" else Path(args[0]).name
        raise RuntimeError(f"{label} exited with status {task.returncode}. {hint}")
    return task.stdout.decode("utf-8", errors="replace")


def python_tests(*args):
    text = run(sys.executable, "-B", *args)
    found = re.search(r"Ran (\d+) tests? in .+?\n\s*OK\s*$", text)
    require(found and int(found[1]) > 0, "Missing or skipped Python tests")
    return int(found[1])


def java_counts(names):
    reports = ROOT / "workflow/target/surefire-reports"
    total = 0
    for name in names:
        suite = ElementTree.parse(reports / f"TEST-dev.shortener.workflow.{name}.xml").getroot()
        require(int(suite.attrib["tests"]) > 0 and all(int(suite.attrib[k]) == 0
                for k in ("failures", "errors", "skipped")), "Incomplete Java test suite")
        total += int(suite.attrib["tests"])
    return total


def suite(report, offline):
    for name in ("test_source_agent", "test_source_desk", "test_source_flow"):
        print("Checking", name, flush=True)
        report[name] = python_tests("tools/engineering-workspace/" + name + ".py")
    print("Checking the standalone Tests page and its HTTP API", flush=True)
    web = run("bash", "web/run.sh", "--test")
    require("PASS: Java runtime floor" in web, "Missing reviewer HTTP test result")
    report["reviewerHttp"] = "passed"
    print("Verifying linked revisions and review signatures", flush=True)
    evidence = run(sys.executable, "-B", "evidence/revision-demo/check.py")
    require("Demo signatures verified." in evidence, "Revision signature check missing")
    report["linkedRevisionSignatures"] = "verified"
    print("Checking the Spring launcher and policy tests", flush=True)
    report["launcher"] = python_tests("-m", "unittest", "discover", "-s", "spring-demo", "-p", "test_*.py")
    report["defensiveChecks"] = python_tests("review-ci/test_review.py")
    print("Building workflow and running focused JVM tests", flush=True)
    run("mvn", "-B", "--no-transfer-progress", *(["-o"] if offline else []),
        "-f", "workflow/pom.xml", "-Dtest=" + ",".join(FOCUSED), "package", timeout=420)
    report["jvm"] = java_counts(FOCUSED)
    print("Checking isolation, then the PostgreSQL graph", flush=True)
    report["isolation"] = python_tests("runner/isolation/test-isolation.py")
    print("Running the two workflow tests on temporary PostgreSQL", flush=True)
    text = run("bash", "tools/review-graph.sh")
    require(all("PASS " + n in text for n in GRAPH), "Expected both public graph exercises")
    report["graph"] = java_counts(GRAPH)
    print("Testing retirement before and after simulated owner approval", flush=True)
    run("bash", "tools/with-postgres.sh", "mvn", "-o", "-B", "-f", "workflow/pom.xml",
        "-Dtest=TaskGraphTest#supersededSourceKeepsHistoryAndCannotPromoteOrResume", "test")
    report["retiredProposal"] = java_counts(["TaskGraphTest"])
    require(report["retiredProposal"] == 2, "Expected both retirement cases")
    print("Running all three Spring variants", flush=True)
    text = run("bash", "scenarios/analytics-v2/check.sh", *(["-o"] if offline else []), timeout=540)
    totals = re.findall(r"Tests run: (\d+), Failures: 0, Errors: 0, Skipped: 0\s*$", text, re.M)
    require(len(totals) == 3 and all(name + " passed" in text for name in VARIANTS),
            "Missing analytics evidence")
    report["analytics"] = dict(zip(VARIANTS, map(int, totals)))
    print("Starting temporary Spring service, checking HTTP and restart behavior", flush=True)
    text = run(sys.executable, "-B", "spring-demo/run.py", "--check", *(["--offline"] if offline else []))
    require('"restart": "passed"' in text, "Missing restart evidence")
    report["springHttpAndRestart"] = "passed"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--revision", required=True)
    p.add_argument("--image", type=Path, help="Local Docker archive of the Spring image")
    p.add_argument("--offline-tests", action="store_true", help="Use cached Maven dependencies for local testing")
    p.add_argument("--tests-only", action="store_true", help="Local suite without networked scanning")
    args = p.parse_args()
    dest = args.output.resolve()
    require(os.geteuid() != 0 and not dest.is_relative_to(ROOT), "Use a non-root user and an external results folder")
    require(re.fullmatch("[a-f0-9]{40}", args.revision), "Provide the full source revision")
    require(sys.prefix != sys.base_prefix and not Path(sys.prefix).resolve().is_relative_to(ROOT),
            "Use the dedicated virtual environment outside the checkout")
    require(not any(k.startswith(("WORKFLOW_DB_", "SHORTENER_DB_")) for k in os.environ),
            "Remove database settings. These tests use temporary clusters only.")
    dest.mkdir(mode=0o700, exist_ok=False)
    report = {"schema": 1, "revision": args.revision, "tests": {}, "audit": {},
              "scope": "public snapshot", "startedUnix": int(time.time())}
    suite(report["tests"], args.offline_tests)
    if not args.tests_only:
        image = args.image.resolve(strict=True) if args.image else None
        if image:
            with image.open("rb") as fp:
                report["imageArchiveSha256"] = hashlib.file_digest(fp, "sha256").hexdigest()
        inspect(ROOT, Path(sys.prefix), report["audit"], image)
    report["finishedUnix"] = int(time.time())
    result = (json.dumps(report, indent=2, sort_keys=True) + "\n").encode()
    (dest / "review.json").write_bytes(result)
    (dest / "SHA256SUMS.txt").write_text(hashlib.sha256(result).hexdigest() + "  review.json\n", encoding="ascii")
    print(result.decode(), flush=True)


if __name__ == "__main__":
    main()
