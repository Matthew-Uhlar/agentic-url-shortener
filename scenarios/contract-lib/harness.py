"""Trusted contract verifier for the shortener scenarios. Never promotes a run.

verify <proposal.json> --runs <dir> [--answer <id>] [--baseline <dir>]

Stages: admission -> isolation -> baselineBuild -> build -> moduleTests -> app -> contract.
Exit 0 verified, 1 rejected, 2 blocked. The receipt (schema 2) is rewritten atomically as
the run progresses and receipt.sha256 is written only once the state is final.
Candidate code never runs outside a bubblewrap sandbox: no sandbox means `blocked`
before anything is built (there is no unsandboxed fallback).
"""
import argparse
import glob
import hashlib
import json
import os
import platform
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import xml.etree.ElementTree as ElementTree

import admission
import checks
import containment
import importer
import sandbox
from client import Client
from db import Database

SCHEMA = 2
EXIT = {"verified": 0, "rejected": 1, "blocked": 2}
JAR_CAP = 128 << 20
LOG_CAP = 256 << 10
REPORT_CAP = 8 << 20
HEALTH_SECONDS = 90
WATCHDOG_GRACE = 30
OFFLINE_MARKERS = ("offline mode", "could not be resolved", "Could not resolve",
                   "Non-resolvable", "Cannot access", "PluginResolutionException",
                   "was not found in", "has not been downloaded")
REVIEWER_DIR = "scenarios/contract-lib/reviewer-tests"
REVIEWER_DEST = "shortener/src/test/java/dev/shortener/reviewer"
REVIEWER_PACKAGE = "dev.shortener.reviewer"
TEST_METHOD_RE = re.compile(r"@Test\s+(?:public\s+)?void\s+(\w+)\s*\(")
WATCHDOG = r"""
import os, select, signal, sys, time
target, end = int(sys.argv[1]), time.monotonic() + float(sys.argv[2])
groups, buf = set(), b""
while True:
    left = end - time.monotonic()
    if left <= 0:
        break
    if select.select([0], [], [], left)[0]:
        chunk = os.read(0, 4096)
        if not chunk:
            sys.exit(0)
        buf += chunk
        *lines, buf = buf.split(b"\n")
        for line in lines:
            if line.startswith(b"-"):
                groups.discard(int(line[1:]))
            elif line:
                groups.add(int(line))
for group in groups:
    try:
        os.killpg(group, signal.SIGKILL)
    except OSError:
        pass
try:
    os.kill(target, signal.SIGKILL)
except OSError:
    pass
"""


class Outcome(Exception):
    def __init__(self, state, reason):
        super().__init__(reason)
        self.state, self.reason = state, reason


class Interrupted(BaseException):
    """SIGTERM/SIGINT or the hard deadline (SIGALRM). Not catchable by `except Exception`."""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def save_receipt(folder, receipt):
    data = (json.dumps(receipt, indent=2, sort_keys=True) + "\n").encode()
    temporary = folder / "receipt.tmp"
    temporary.write_bytes(data)
    os.replace(temporary, folder / "receipt.json")
    if receipt["state"] != "running":
        sums = folder / "receipt.sha256.tmp"
        sums.write_text(digest(data) + "  receipt.json\n")
        os.replace(sums, folder / "receipt.sha256")
    return data


class Deadline:
    def __init__(self, seconds):
        self.end = time.monotonic() + seconds

    def left(self):
        remaining = self.end - time.monotonic()
        if remaining <= 0:
            raise Outcome("blocked", "verifier time budget (VERIFY_TIMEOUT_SECONDS) exhausted")
        return remaining


def clean_env():
    env = {k: os.environ[k] for k in ("PATH", "LC_ALL", "HOME", "JAVA_HOME") if k in os.environ}
    env.setdefault("PATH", "/usr/bin:/bin")
    env.setdefault("LC_ALL", "C")
    return env


class Watchdog:
    """A separate process that SIGKILLs every sandbox process group and then the verifier
    itself if the verifier is still alive WATCHDOG_GRACE s after its deadline."""

    def __init__(self, seconds):
        self.proc = subprocess.Popen([sys.executable, "-I", "-c", WATCHDOG, str(os.getpid()),
                                      str(seconds)], stdin=subprocess.PIPE,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=True)

    def _send(self, line):
        try:
            self.proc.stdin.write(line.encode())
            self.proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def track(self, pgid):
        self._send(f"{pgid}\n")

    def untrack(self, pgid):
        self._send(f"-{pgid}\n")

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()


class Sandbox:
    """One bwrap sandbox running the trusted launcher; JSON events in, commands out."""

    def __init__(self, verifier, argv, log_name):
        self.verifier = verifier
        self.log_path = verifier.folder / log_name
        with open(self.log_path, "wb") as log:
            group = verifier.containment
            self.proc = subprocess.Popen(argv, env={"PATH": "/usr/bin:/bin"}, cwd="/",
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=log, start_new_session=True,
                                         preexec_fn=group.enter if group else None,
                                         umask=0o022)  # dirs bwrap creates must be 0755
        verifier.live.add(self)
        if verifier.watchdog:
            verifier.watchdog.track(self.proc.pid)
        self.events = queue.Queue(maxsize=500)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            for line in self.proc.stdout:
                try:
                    item = json.loads(line[:8192])
                except ValueError:
                    continue
                if isinstance(item, dict):
                    try:
                        self.events.put_nowait(item)
                    except queue.Full:
                        pass
        except (OSError, ValueError):
            pass
        try:
            self.events.put_nowait({"event": "launcher-exited"})
        except queue.Full:
            pass

    def send(self, **cmd):
        try:
            self.proc.stdin.write((json.dumps(cmd) + "\n").encode())
            self.proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def wait_for(self, names, seconds):
        """First event named in `names` (or launcher-exited); None on timeout."""
        end = time.monotonic() + seconds
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                return None
            try:
                item = self.events.get(timeout=min(remaining, 1.0))
            except queue.Empty:
                continue
            if item.get("event") in names or item.get("event") == "launcher-exited":
                if item.get("event") == "launcher-exited":
                    self.events.put(item)
                return item

    def pending(self, name, **match):
        """Non-blocking: was an event like this already emitted?"""
        seen, found = [], None
        while True:
            try:
                item = self.events.get_nowait()
            except queue.Empty:
                break
            if found is None and item.get("event") == name and \
                    all(item.get(k) == v for k, v in match.items()):
                found = item
            seen.append(item)
        for item in seen:
            self.events.put_nowait(item)
        return found

    def close(self, grace=15):
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass
        self.kill()

    def kill(self):
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        self.proc.wait()
        for stream in (self.proc.stdin, self.proc.stdout):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
        if self.verifier.watchdog:
            self.verifier.watchdog.untrack(self.proc.pid)
        self.verifier.live.discard(self)
        data = self.log_path.read_bytes()
        if len(data) > LOG_CAP:
            self.log_path.write_bytes(data[-LOG_CAP:])


class ReportInvalid(ValueError):
    pass


def _count(root, name):
    value = root.get(name)
    if value is None or not value.isdigit() or len(value) > 9:
        raise ReportInvalid(f"attribute {name} missing or not a count")
    return int(value)


def validate_report(path):
    """A surefire TEST-*.xml, checked whole: a <testsuite> with tests/failures/errors/skipped
    counts that agree with its <testcase> elements, every testcase named. Returns
    {"suite", "tests", "failures", "errors", "skipped", "cases": [names]}."""
    if b"<!doctype" in Path(path).read_bytes().lower():
        raise ReportInvalid("DOCTYPE in report")  # no entity expansion, ever
    try:
        root = ElementTree.parse(path).getroot()
    except (ElementTree.ParseError, OSError) as error:
        raise ReportInvalid(f"not well-formed XML ({type(error).__name__})")
    if root.tag != "testsuite" or not root.get("name"):
        raise ReportInvalid("root is not a named <testsuite>")
    counts = {k: _count(root, k) for k in ("tests", "failures", "errors", "skipped")}
    cases = root.findall("testcase")
    if counts["tests"] != len(cases):
        raise ReportInvalid(f"tests={counts['tests']} but {len(cases)} <testcase> elements")
    seen = {"failures": 0, "errors": 0, "skipped": 0}
    names = []
    for case in cases:
        if not case.get("name") or not case.get("classname"):
            raise ReportInvalid("a <testcase> without name or classname")
        names.append(case.get("name").removesuffix("()"))
        tags = {child.tag for child in case}
        seen["failures"] += bool(tags & {"failure", "rerunFailure", "flakyFailure"})
        seen["errors"] += bool(tags & {"error", "rerunError", "flakyError"})
        seen["skipped"] += "skipped" in tags
    for key, value in seen.items():
        if value > counts[key]:
            raise ReportInvalid(f"{value} {key} in testcases but {key}={counts[key]}")
    return {"suite": root.get("name"), **counts, "cases": names}


class Verifier:
    def __init__(self, profile, root, trusted, snapshot, args, folder, receipt, binding=None):
        self.profile, self.root, self.snapshot = profile, Path(root), Path(snapshot)
        self.args, self.folder, self.receipt = args, folder, receipt
        self.binding = binding or {}
        self.stages = receipt["stages"]
        self.env = clean_env()
        self.deadline = Deadline(int(os.environ.get("VERIFY_TIMEOUT_SECONDS", "600")))
        self.app_runner = None  # tests may replace the app command line
        self.live = set()
        self.watchdog = None
        self.containment = None
        self.make_containment = containment.create  # tests may replace it
        self.reviewer_suites = {}

    def save(self):
        save_receipt(self.folder, self.receipt)

    def fail(self, stage, state, reason):
        self.stages[stage] = "failed" if state == "rejected" else "blocked"
        raise Outcome(state, reason)

    # ------------------------------------------------------------ admission
    def admit(self, work):
        b = self.binding
        try:
            patch = admission.read_proposal(self.args.proposal, self.profile["scenario"],
                                            b["requirementSha256"], b.get("answer"),
                                            b.get("revisedRequirementSha256"))
            (self.folder / "candidate.patch").write_bytes(patch)
            self.receipt["patchSha256"] = digest(patch)
            # One immutable snapshot of the trusted baseline: hashed, patched, and built.
            snapshot = work / "baseline"
            admission.copy_baseline(b["baseline"], snapshot)
            self.receipt["baselineManifestSha256"] = admission.manifest_digest(
                admission.manifest(snapshot))
            tree = work / "tree"
            admitted = admission.admit(patch, snapshot, tree, self.env, b["targets"])
        except admission.AdmissionError as error:
            self.fail("admission", "rejected", "admission: " + str(error))
        for path, sha in admitted.items():
            copy = self.folder / "files" / path
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes((tree / path).read_bytes())
        self.receipt.update(admittedFiles=admitted,
                            candidateSha256=admission.candidate_digest(admitted))
        self.stages["admission"] = "passed"
        self.save()
        self.install_reviewer_tests(tree)
        return snapshot, tree

    def install_reviewer_tests(self, tree):
        """Copy the trusted reviewer-owned test sources of every checked stage into the
        admitted tree at the reserved path (admission refuses candidate files there).
        Their digests join trustedFilesSha256; their suites must pass in moduleTests."""
        self.reviewer_suites = {}
        installed = {}
        base = self.root / REVIEWER_DIR
        for stage in self.binding.get("stages") or []:
            folder = base / f"stage{stage}"
            if not folder.is_dir():
                continue
            for source in sorted(folder.glob("*.java")):
                data = source.read_bytes()
                dest = tree / REVIEWER_DEST / source.name
                dest.parent.mkdir(parents=True, exist_ok=True)
                if dest.exists() or dest.is_symlink():
                    raise Outcome("blocked", "reviewer test path already occupied")
                dest.write_bytes(data)
                rel = f"{REVIEWER_DIR}/stage{stage}/{source.name}"
                installed[rel] = digest(data)
                cases = TEST_METHOD_RE.findall(data.decode("utf-8"))
                self.reviewer_suites[f"{REVIEWER_PACKAGE}.{source.stem}"] = sorted(cases)
        self.receipt["trustedFilesSha256"].update(installed)
        self.receipt["reviewerTests"] = {"installedAt": REVIEWER_DEST, "files": installed,
                                         "suites": self.reviewer_suites}
        self.save()

    # ------------------------------------------------------------ isolation (fail closed)
    def require_isolation(self):
        bwrap = sandbox.find_bwrap(self.env)
        why = None
        if os.geteuid() != 0:
            why = ("the verifier must run as root so candidate code can be dropped to "
                   "'nobody', apart from PostgreSQL and the checker")
        elif not bwrap:
            why = "bubblewrap (bwrap) is not installed"
        elif not sandbox.probe(bwrap, self.env):
            why = "bwrap cannot create the namespaces and mounts it needs here"
        elif not sandbox.maven_home(self.env):
            why = "mvn not found on PATH"
        if why:
            self.receipt["isolation"] = "unavailable"
            self.fail("isolation", "blocked", f"sandbox unavailable: {why}; nothing was built")
        self.receipt["isolation"] = "bwrap"
        try:
            self.containment = self.make_containment()
        except containment.Unavailable as error:
            self.receipt["containment"] = {"kind": "unavailable",
                                           "reason": checks.snippet(error, 300)}
            self.fail("isolation", "blocked", "aggregate containment (cgroup memory/pids/cpu "
                      "limits) unavailable; nothing was built")
        self.receipt["containment"] = self.containment.describe()
        self.receipt.setdefault("toolchain", {}).update(maven_identity(self.env))
        self.stages["isolation"] = "passed"
        self.save()
        return bwrap

    def close_containment(self):
        group, self.containment = self.containment, None
        if group is None:
            return
        stats = group.stats()
        group.close()
        if isinstance(self.receipt.get("containment"), dict):
            self.receipt["containment"].update(stats)

    # ------------------------------------------------------------ builds
    def pg_bin(self):
        found = sorted(glob.glob("/usr/lib/postgresql/*/bin/initdb"),
                       key=lambda p: int(Path(p).parts[-3]) if Path(p).parts[-3].isdigit() else 0)
        return str(Path(found[-1]).parent) if found else None

    def java(self):
        if self.env.get("JAVA_HOME"):
            return str(Path(os.path.realpath(self.env["JAVA_HOME"])) / "bin/java")
        found = shutil.which("java", path=self.env["PATH"])
        return os.path.realpath(found) if found else None

    def sandboxed_build(self, name, src, bwrap, work, test):
        """Returns (built event, tested event or None, io out dir)."""
        io_dir = work / f"io-{name}"
        io_dir.mkdir()
        io_dir.chmod(0o711)  # mkdir's mode is masked by the 077 umask
        out = io_dir / "out"
        out.mkdir(mode=0o700)
        java_home = os.path.realpath(self.env.get("JAVA_HOME") or
                                     str(Path(self.java() or "/usr/bin/java").parents[1]))
        spec = {"mode": "build", "src": "/src", "repo": sandbox.M2_REPO,
                "mvn": str(Path(sandbox.maven_home(self.env)) / "bin" / "mvn"),
                "javaHome": java_home, "lcAll": self.env.get("LC_ALL", "C"),
                "pgBin": self.pg_bin(), "test": test,
                "seconds": max(30, int(self.deadline.left()) - 30)}
        (io_dir / "spec.json").write_text(json.dumps(spec))
        binds = [("ro", src, "/src")]
        repo = sandbox.m2_repository(self.env)
        if repo:
            binds.append(("ro", repo, sandbox.M2_REPO))
        conf = sandbox.write_maven_conf(work / f"maven-conf-{name}")
        argv = sandbox.launcher_command(bwrap, self.env, self.snapshot, io_dir, binds,
                                        maven_conf=conf)
        box = Sandbox(self, argv, f"{name}-launcher.log")
        try:
            built = box.wait_for({"built"}, self.deadline.left())
            tested = None
            if test and built and built.get("jar"):
                tested = box.wait_for({"tested", "postgres-failed"}, self.deadline.left())
        finally:
            box.close(grace=10)
        for log in ("build.log", "test.log"):
            try:
                importer.import_file(str(out), log, str(self.folder / f"{name}-{log}"), LOG_CAP)
            except (importer.ImportRefused, OSError):
                pass
        if built is None or (test and built.get("jar") and tested is None):
            self.deadline.left()  # a wait that ran out with the budget: blocked, say why
        return built, tested, out

    def log_text(self, name):
        path = self.folder / name
        return path.read_bytes().decode("utf-8", "replace") if path.is_file() else ""

    def offline(self, name, code):
        text = self.log_text(name)
        return code != 0 and any(m in text for m in OFFLINE_MARKERS) and \
            "COMPILATION ERROR" not in text

    def import_jar(self, out, name, reported):
        jars = self.jars
        dest = jars / f"{name}.jar"
        sha, _ = importer.import_file(str(out), "app.jar", str(dest), JAR_CAP)
        dest.chmod(0o444)  # readable by 'nobody' through the read-only /jars bind
        if reported and sha != reported:
            raise importer.ImportRefused("jar changed between the sandbox and the host import")
        return sha

    def build_baseline(self, snapshot, bwrap, work):
        built, _, out = self.sandboxed_build("baseline", snapshot, bwrap, work, test=False)
        if not built or built.get("event") != "built" or built.get("exit") != 0 \
                or not built.get("jar"):
            self.fail("baselineBuild", "blocked",
                      "the pinned baseline did not build (see baseline-build.log)")
        try:
            self.receipt["baselineJarSha256"] = self.import_jar(out, "baseline",
                                                                built.get("jarSha256"))
        except importer.ImportRefused as refused:
            self.fail("baselineBuild", "blocked", f"baseline jar import refused: {refused}")
        self.stages["baselineBuild"] = "passed"
        self.save()
        return "/jars/baseline.jar"

    def build_candidate(self, tree, bwrap, work):
        if not (tree / "shortener/pom.xml").is_file():
            self.fail("build", "rejected", "build: shortener/pom.xml is missing")
        built, tested, out = self.sandboxed_build("candidate", tree, bwrap, work, test=True)
        if not built or built.get("event") != "built":
            self.fail("build", "blocked", "build sandbox stopped unexpectedly")
        self.receipt["buildExit"] = built.get("exit")
        if built.get("exit") == "timeout":
            self.fail("build", "blocked", "build exceeded the verifier time budget")
        if built.get("exit") != 0:
            if self.offline("candidate-build.log", built.get("exit")):
                self.fail("build", "blocked", "build needs artifacts missing from the offline cache")
            self.fail("build", "rejected", "build: mvn package failed (see candidate-build.log)")
        if not built.get("jar"):
            self.fail("build", "rejected", "build: no regular jar at the expected path ("
                      + str(built.get("refused", "missing"))[:120] + ")")
        try:
            self.receipt["jarSha256"] = self.import_jar(out, "candidate", built.get("jarSha256"))
        except importer.ImportRefused as refused:
            self.fail("build", "rejected", f"build: jar import refused: {refused}")
        self.stages["build"] = "passed"
        self.save()
        self.module_tests(tested, out)
        return "/jars/candidate.jar"

    def module_tests(self, tested, out):
        if not tested or tested.get("event") != "tested":
            self.fail("moduleTests", "blocked", "module-test sandbox could not run the tests")
        totals = {"run": 0, "failures": 0, "errors": 0, "skipped": 0, "suites": 0}
        keep = self.folder / "surefire"
        keep.mkdir()
        reports, invalid, suites = {}, [], {}
        for name in importer.list_regular(str(out), "reports", ".xml", 1000):
            try:
                sha, _ = importer.import_file(str(out), f"reports/{name}", str(keep / name),
                                              REPORT_CAP)
            except importer.ImportRefused:
                invalid.append(name)
                continue
            reports[name] = sha
            if not name.startswith("TEST-"):
                continue
            try:
                report = validate_report(keep / name)
            except ReportInvalid as error:
                invalid.append(f"{name}: {error}")
                continue
            suites[report["suite"]] = report
            totals["suites"] += 1
            totals["run"] += report["tests"]
            for key in ("failures", "errors", "skipped"):
                totals[key] += report[key]
        totals["exit"] = tested.get("exit")
        totals["reportsSha256"] = reports
        missing = []
        for suite, cases in sorted(self.reviewer_suites.items()):
            found = suites.get(suite)
            if found is None or sorted(found["cases"]) != cases or found["failures"] \
                    or found["errors"] or found["skipped"]:
                missing.append(suite)
        totals["reviewerSuites"] = {
            suite: ("passed" if suite not in missing else
                    "absent" if suite not in suites else "failed or incomplete")
            for suite in sorted(self.reviewer_suites)}
        totals["invalidReports"] = [checks.snippet(i, 120) for i in invalid[:10]]
        self.receipt["moduleTests"] = totals
        if tested.get("exit") == "timeout":
            self.fail("moduleTests", "blocked", "module tests exceeded the verifier time budget")
        if tested.get("exit") != 0 and self.offline("candidate-test.log", tested.get("exit")):
            self.fail("moduleTests", "blocked", "module tests need artifacts missing offline")
        if tested.get("exit") != 0 or totals["failures"] or totals["errors"]:
            self.fail("moduleTests", "rejected",
                      f"module tests failed ({totals['failures']} failures, {totals['errors']} "
                      f"errors, mvn exit {tested.get('exit')}; see candidate-test.log)")
        if invalid:
            self.fail("moduleTests", "rejected", "module tests: invalid surefire report ("
                      + checks.snippet(invalid[0], 120) + ")")
        if totals["run"] == 0:
            self.fail("moduleTests", "rejected", "module tests: no test reports were produced")
        if totals["skipped"]:
            self.fail("moduleTests", "rejected", f"module tests: {totals['skipped']} skipped "
                      "(a database was provided, so no test may be skipped)")
        if missing:
            self.fail("moduleTests", "rejected", "module tests: reviewer-owned suite not run "
                      "and passed: " + ", ".join(missing))
        self.stages["moduleTests"] = "passed"
        self.save()

    # ------------------------------------------------------------ app phases
    def app_command(self, java):
        return [java, "-Xmx512m", "-XX:+UseSerialGC", "-XX:TieredStopAtLevel=1",
                "-XX:-UsePerfData", "-Djava.io.tmpdir={tmp}", "-jar", "{jar}"]

    def start_app(self, box, jar, client, label):
        """Start an app and wait for health UP. Returns None or a failure reason."""
        box.send(cmd="start", jar=jar)
        started = box.wait_for({"app-started"}, 30)
        if not started or started.get("event") != "app-started":
            return f"{label}: the launcher could not start the app"
        generation = started["generation"]
        end = time.monotonic() + HEALTH_SECONDS
        while True:
            self.deadline.left()
            if box.pending("launcher-exited"):
                return f"{label}: the app sandbox stopped unexpectedly"
            if box.pending("app-exited", generation=generation):
                return f"{label}: process exited before becoming healthy"
            if time.monotonic() > end:
                return f"{label}: /actuator/health not UP within {HEALTH_SECONDS} s"
            try:
                resp = client.get("/actuator/health", seconds=10)
                if resp.status == 200 and resp.json().get("status") == "UP":
                    return None
            except Exception:
                pass
            time.sleep(0.5)

    def stop_app(self, box):
        box.send(cmd="stop")
        box.wait_for({"app-stopped"}, 40)

    def stop_db(self, box):
        box.send(cmd="stop-db")
        if not box.wait_for({"db-stopped"}, 30):
            raise checks.CheckFailed("could not stop the database")

    def run_app(self, bwrap, work, baseline_jar, candidate_jar):
        java, pg_bin = self.java(), self.pg_bin()
        if not java or not pg_bin:
            self.fail("app", "blocked", "java or PostgreSQL server binaries not found")
        io_dir = work / "io-app"
        io_dir.mkdir()
        io_dir.chmod(0o711)
        app_env = {k: v for k, v in self.env.items() if k not in ("HOME", "PATH")}
        app_env.update(PATH="/usr/bin:/bin", SHORTENER_BASE_URL=checks.BASE_URL)
        spec = {"mode": "app", "pgBin": pg_bin, "env": app_env,
                "app": self.app_runner or self.app_command(java)}
        (io_dir / "spec.json").write_text(json.dumps(spec))
        (io_dir / "spec.json").chmod(0o600)
        argv = sandbox.launcher_command(bwrap, self.env, self.snapshot, io_dir,
                                        [("ro", self.jars, "/jars")])
        box = Sandbox(self, argv, "app-launcher.log")
        stages = self.binding["stages"]
        deadline = self.deadline.end
        try:
            ready = box.wait_for({"postgres-ready", "postgres-failed"}, 60)
            if not ready or ready.get("event") != "postgres-ready":
                self.fail("app", "blocked", "PostgreSQL could not start for the app run ("
                          + checks.snippet((ready or {}).get("step") or
                                           (ready or {}).get("event") or "timeout", 40) + ")")
            db = Database(pg_bin, io_dir / "pg", ready["port"], io_dir / "pg" / "server.log")
            client = Client(unix=str(io_dir / "http.sock"), timeout=10, request_seconds=20)
            ctx = checks.Context(client, db=db)
            results = []
            if baseline_jar:
                why = self.start_app(box, baseline_jar, client, "baseline app")
                if why:
                    self.fail("app", "blocked", why)
                try:
                    checks.seed_baseline(ctx, self.binding["baselineStages"])
                except Exception as error:
                    self.fail("app", "blocked", "could not seed the baseline app: "
                              + checks.snippet(error, 120))
                self.stop_app(box)
            why = self.start_app(box, candidate_jar, client, "app")
            if why:
                self.fail("app", "rejected", why)
            self.stages["app"] = "passed"
            self.save()
            if self.profile.get("smokeChecks"):
                # Post-promotion smoke (smoke.py): only the given checks, no restart phases.
                return checks.run_list(ctx, self.profile["smokeChecks"], deadline)
            if baseline_jar:
                results += checks.run_list(ctx, checks.upgrade_checks(stages), deadline)
            results += checks.run_checks(client, stages, expiry=self.profile.get("expiry", False),
                                         policy_only=self.profile.get("policyOnly", False),
                                         deadline=deadline, ctx=ctx, storage=True)
            checks.before_restart(ctx, stages)
            self.stop_app(box)
            why = self.start_app(box, candidate_jar, client, "restarted app")
            restart = checks.restart_checks(stages)
            if why:
                results += [{"id": i, "stage": s, "result": "fail",
                             "reason": checks.snippet(why, 150)} for i, s, _ in restart]
            else:
                results += checks.run_list(ctx, restart, deadline)
            results += checks.run_list(ctx, checks.db_down_check(lambda: self.stop_db(box)),
                                       deadline)
        except checks.VerifierTimeout:
            raise Outcome("blocked", "verifier time budget exhausted during checks")
        finally:
            box.close(grace=20)
            for name in sorted(os.listdir(io_dir)):
                if name.startswith("app") and name.endswith(".log"):
                    try:
                        importer.import_file(str(io_dir), name, str(self.folder / name), LOG_CAP)
                    except (importer.ImportRefused, OSError):
                        pass
        return results

    def contract(self, results):
        data = (json.dumps({"checks": results}, indent=2) + "\n").encode()
        (self.folder / "checks.json").write_bytes(data)
        failed = [r["id"] for r in results if r["result"] != "pass"]
        self.receipt.update(caseCount=len(results), checksSha256=digest(data),
                            passedCount=len(results) - len(failed), failedChecks=failed[:20])
        if failed:
            self.stages["contract"] = "failed"
            more = f" (+{len(failed) - 3} more)" if len(failed) > 3 else ""
            raise Outcome("rejected", f"{len(failed)} of {len(results)} contract checks failed: "
                          + ", ".join(failed[:3]) + more)
        self.stages["contract"] = "passed"
        return f"all {len(results)} contract checks passed"

    # Seams the tests replace (fake builds) without touching isolation or the app phases.
    def builds(self, snapshot, tree, bwrap, work):
        baseline = (self.build_baseline(snapshot, bwrap, work)
                    if self.binding.get("baselineStages") else None)
        if baseline is None:
            self.stages["baselineBuild"] = "skipped"
        return baseline, self.build_candidate(tree, bwrap, work)

    def run(self):
        work = Path(tempfile.mkdtemp(prefix="contract-verify-"))
        self.jars = work / "jars"
        self.jars.mkdir()
        self.jars.chmod(0o755)
        try:
            snapshot, tree = self.admit(work)
            bwrap = self.require_isolation()
            baseline_jar, candidate_jar = self.builds(snapshot, tree, bwrap, work)
            results = self.run_app(bwrap, work, baseline_jar, candidate_jar)
            return "verified", self.contract(results)
        finally:
            self.kill_sandboxes()
            self.close_containment()
            if not os.environ.get("VERIFY_KEEP_WORK"):
                shutil.rmtree(work, ignore_errors=True)

    def smoke(self, tree):
        """Build an already-promoted tree (no admission) and run profile['smokeChecks']."""
        work = Path(tempfile.mkdtemp(prefix="contract-smoke-"))
        self.jars = work / "jars"
        self.jars.mkdir()
        self.jars.chmod(0o755)
        self.binding = {"stages": [1], "baselineStages": []}
        try:
            bwrap = self.require_isolation()
            jar = self.build_candidate(Path(tree), bwrap, work)
            return self.run_app(bwrap, work, None, jar)
        finally:
            self.kill_sandboxes()
            self.close_containment()
            shutil.rmtree(work, ignore_errors=True)

    def kill_sandboxes(self):
        for box in list(self.live):
            box.kill()
        if self.containment is not None:
            self.containment.kill_all()


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("proposal", type=Path)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, default=None,
                        help="optional; must be the scenario's trusted baseline if given")
    parser.add_argument("--answer", default=None)
    return parser.parse_args(argv)


def toolchain(env):
    release = Path(env.get("JAVA_HOME", "/usr/lib/jvm/java-21-openjdk-amd64")) / "release"
    return {"machine": platform.machine(), "kernel": platform.release(),
            "python": platform.python_version(),
            "javaReleaseSha256": digest(release.read_bytes()) if release.is_file() else None}


def maven_identity(env):
    """`mvn -v` first line (trusted installation, run outside any sandbox with a clean
    environment and no settings read) and the Resolver version from Maven's lib/ jars."""
    home = sandbox.maven_home(env)
    out = {"maven": None, "mavenResolver": None}
    if not home:
        return out
    jars = sorted(glob.glob(os.path.join(home, "lib", "maven-resolver-api-*.jar")))
    if jars:
        out["mavenResolver"] = Path(jars[-1]).name[len("maven-resolver-api-"):-len(".jar")]
    run_env = {k: env[k] for k in ("PATH", "LC_ALL", "JAVA_HOME") if k in env}
    run_env["MAVEN_SKIP_RC"] = "1"
    try:
        done = subprocess.run([str(Path(home) / "bin" / "mvn"), "-v"], capture_output=True,
                              timeout=60, env=run_env, stdin=subprocess.DEVNULL, cwd="/")
        lines = [line for line in done.stdout.decode("utf-8", "replace").splitlines()
                 if line.startswith("Apache Maven")]
        out["maven"] = lines[0][:120] if lines else None
    except (OSError, subprocess.SubprocessError):
        pass
    return out


def install_interrupts():
    """SIGTERM, SIGINT and SIGALRM (the hard deadline) raise Interrupted once, from any
    blocking call. Returns a function that restores the previous handlers."""
    fired = []

    def interrupt(signum, _frame):
        if fired:
            return
        fired.append(signum)
        raise Interrupted("deadline" if signum == signal.SIGALRM else f"signal {signum}")

    previous = {s: signal.signal(s, interrupt) for s in (signal.SIGTERM, signal.SIGINT,
                                                         signal.SIGALRM)}

    def restore():
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return restore


def main(profile, root, trusted, snapshot, argv=None, configure=None):
    """profile: scenario, verifier, expiry, policyOnly. trusted: {path: sha256}."""
    args = parse_args(argv)
    os.umask(0o077)
    budget = int(os.environ.get("VERIFY_TIMEOUT_SECONDS", "600"))
    restore = install_interrupts()
    args.runs.mkdir(parents=True, exist_ok=True)
    run_id = str(uuid4())
    folder = args.runs / run_id
    folder.mkdir(mode=0o700)
    receipt = {
        "schema": SCHEMA, "runId": run_id, "startedAt": timestamp(), "state": "running",
        "fixture": profile["scenario"], "verifier": profile["verifier"],
        "checkProfile": {"expiry": profile.get("expiry", False),
                         "policyOnly": profile.get("policyOnly", False), "stages": None},
        "requirementSha256": None, "revisedRequirementSha256": None, "answer": args.answer,
        "trustedFilesSha256": dict(trusted),
        "stages": {s: "pending" for s in ("admission", "isolation", "baselineBuild", "build",
                                          "moduleTests", "app", "contract")},
        "caseCount": 0, "approval": "none", "isolation": "pending",
        "toolchain": toolchain(clean_env()),
    }
    save_receipt(folder, receipt)
    verifier = Verifier(profile, root, trusted, snapshot, args, folder, receipt)
    if configure:
        configure(verifier)
    verifier.watchdog = Watchdog(budget + WATCHDOG_GRACE)
    signal.alarm(budget)
    try:
        try:
            binding = admission.bind(root, profile["scenario"], profile["verifier"],
                                     args.answer, args.baseline)
        except admission.AdmissionError as error:
            receipt["stages"]["admission"] = "failed"
            raise Outcome("rejected", "admission: " + str(error))
        except admission.BindingBlocked as error:
            receipt["stages"]["admission"] = "blocked"
            raise Outcome("blocked", str(error))
        verifier.binding = binding
        receipt.update(requirementSha256=binding["requirementSha256"],
                       revisedRequirementSha256=binding["revisedRequirementSha256"],
                       answer=binding["answer"], targetPaths=binding["targetPaths"],
                       answerTargetPaths=binding.get("answerTargetPaths"),
                       scenarioKind=binding["kind"])
        receipt["checkProfile"]["stages"] = binding["stages"]
        state, reason = verifier.run()
    except Outcome as outcome:
        state, reason = outcome.state, outcome.reason
    except Interrupted as stop:
        state, reason = "blocked", ("verifier time budget exhausted (hard deadline)"
                                    if str(stop) == "deadline" else "verifier was terminated")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        state, reason = "blocked", "verifier could not finish: " + type(error).__name__
    finally:
        signal.alarm(0)
        verifier.kill_sandboxes()
        verifier.close_containment()
        verifier.watchdog.close()
        restore()
    receipt.update(state=state, reason=reason, finishedAt=timestamp())
    save_receipt(folder, receipt)
    print(f"{state}: {reason}\nEvidence: {folder / 'receipt.json'}")
    return EXIT[state]
