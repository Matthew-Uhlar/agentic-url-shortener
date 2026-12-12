"""Integration: the app sandbox (launcher + PostgreSQL + socket forwarding), the trusted
storage helper, and process cleanup on SIGTERM / SIGINT / the hard deadline.

Needs root, a working bubblewrap and the PostgreSQL server binaries (else skipped). The
app is the stdlib stub (in memory, no database), never a candidate.
"""
import argparse
import glob
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIB = HERE.parent
REPO = LIB.parents[1]
sys.path[:0] = [str(LIB), str(HERE)]

import checks  # noqa: E402
import harness  # noqa: E402
import sandbox  # noqa: E402
from client import Client  # noqa: E402
from db import Database, StorageError  # noqa: E402

ENV = harness.clean_env()
BWRAP = sandbox.find_bwrap(ENV)
PG = sorted(glob.glob("/usr/lib/postgresql/*/bin/initdb"))
READY = bool(PG) and bool(BWRAP) and os.geteuid() == 0 and sandbox.probe(BWRAP, ENV)
LIB_FILES = ("admission.py", "checks.py", "client.py", "containment.py", "db.py", "harness.py",
             "importer.py", "launcher.py", "sandbox.py")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.dir.chmod(0o755)
        self.snapshot = self.dir / "snapshot"
        self.snapshot.mkdir()
        self.snapshot.chmod(0o755)
        for name in LIB_FILES + ("stub_server.py", "db_stub.py"):
            src = LIB / name if name in LIB_FILES else HERE / name
            shutil.copyfile(src, self.snapshot / name)
            (self.snapshot / name).chmod(0o644)
        self.folder = self.dir / "run"
        self.folder.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def verifier(self, binding, profile=None):
        receipt = {"state": "running", "stages": {"app": "pending"}}
        args = argparse.Namespace(proposal=None, baseline=None, answer=None)
        v = harness.Verifier(profile or {}, REPO, {}, self.snapshot, args, self.folder,
                             receipt, binding)
        v.jars = self.dir / "jars"
        v.jars.mkdir()
        v.jars.chmod(0o755)
        for name in ("baseline", "candidate"):
            (v.jars / f"{name}.jar").write_bytes(b"stub")
        return v


@unittest.skipUnless(READY, "needs root, bubblewrap and PostgreSQL server binaries")
class AppPhaseTests(Base):
    def test_in_memory_service_fails_durability_storage_and_db_down(self):
        work = self.dir / "work"
        work.mkdir()
        v = self.verifier({"stages": [1, 2], "baselineStages": [1]})
        v.app_runner = [sys.executable, "-I", "/verifier/stub_server.py", "--stage", "2"]
        results = v.run_app(BWRAP, work, "/jars/baseline.jar", "/jars/candidate.jar")
        failed = {r["id"] for r in results if r["result"] != "pass"}
        self.assertEqual(failed, {
            "u.seeded_clicks_retained", "u.seeded_links_kept",
            "u.legacy_destination_not_revalidated", "s2.storage_referrer_host_only",
            "s2.stats_window_30_days", "s2.recording_failure_keeps_redirect",
            "s2.recording_latency_under_lock", "r.clicks_survive_restart",
            "r.links_survive_restart", "s1.health_503_when_db_down"})
        self.assertEqual(v.stages["app"], "passed")
        self.assertTrue((self.folder / "app1.log").is_file())  # baseline, candidate, restart
        self.assertTrue((self.folder / "app3.log").is_file())

    def test_app_that_never_listens_is_rejected(self):
        work = self.dir / "work"
        work.mkdir()
        v = self.verifier({"stages": [1], "baselineStages": None})
        v.app_runner = [sys.executable, "-I", "-c", "import sys; sys.exit(4)"]
        with self.assertRaises(harness.Outcome) as ctx:
            v.run_app(BWRAP, work, None, "/jars/candidate.jar")
        self.assertEqual(ctx.exception.state, "rejected")
        self.assertEqual(v.stages["app"], "failed")


@unittest.skipUnless(READY, "needs root, bubblewrap and PostgreSQL server binaries")
class TrustedStorageTests(Base):
    def test_roles_scan_lock_and_statement_log(self):
        v = self.verifier({})
        io_dir = self.dir / "io"
        io_dir.mkdir()
        io_dir.chmod(0o711)
        pg_bin = v.pg_bin()
        (io_dir / "spec.json").write_text(json.dumps(
            {"mode": "app", "pgBin": pg_bin, "env": {}, "app": ["/bin/true"]}))
        box = harness.Sandbox(v, sandbox.launcher_command(BWRAP, ENV, self.snapshot, io_dir, []),
                              "launcher.log")
        try:
            ready = box.wait_for({"postgres-ready", "postgres-failed"}, 60)
            self.assertEqual(ready["event"], "postgres-ready")
            db = Database(pg_bin, io_dir / "pg", ready["port"], io_dir / "pg/server.log")
            roles = db.json("""SELECT json_object_agg(rolname, json_build_array(rolsuper,
                rolcreatedb, rolcreaterole, rolbypassrls)) FROM pg_catalog.pg_roles
                WHERE rolname IN ('shortener_app', 'verify_checker')""")
            self.assertEqual(roles, {"shortener_app": [False] * 4, "verify_checker": [False] * 4})
            owner = db.run("SELECT pg_catalog.pg_get_userbyid(datdba) FROM pg_catalog.pg_database "
                           "WHERE datname = 'shortener';").strip()
            self.assertEqual(owner, "shortener_app")
            db.admin("CREATE TABLE public.t (a text, b int); "
                     "INSERT INTO public.t VALUES ('x-secret-y', 1), ('clean', 2);")
            db.grant_checker()
            self.assertEqual(db.rows_containing(["secret"]), {"public.t": 1})
            self.assertEqual(db.rows_containing(["absent-token"]), {})
            with self.assertRaises(StorageError):  # checker is read-only there
                db.run("INSERT INTO public.t VALUES ('z', 3);")
            with self.assertRaises(StorageError):
                db.run("CREATE TABLE public.u (a int);")
            with db.held_lock("public.t"):
                with self.assertRaises(StorageError):
                    db.run("SET lock_timeout = '300ms'; SELECT count(*) FROM public.t;")
            self.assertEqual(db.run("SELECT count(*) FROM public.t;").strip(), "2")
            begin = db.marker()
            db.admin("SELECT 'between-markers';")
            end = db.marker()
            lines = db.statements_between(begin, end, "verify_admin")
            self.assertTrue(any("between-markers" in line for line in lines))
            self.assertEqual(db.statements_between(begin, end, "shortener_app"), [])
        finally:
            box.close(grace=10)


@unittest.skipUnless(READY, "needs root, bubblewrap and PostgreSQL server binaries")
class DbBackedChecksTests(Base):
    """B5/B6 storage checks against a stub that really uses PostgreSQL (db_stub.py)."""
    IDS = ("s1.collision_retries", "s1.malformed_code_no_query", "s2.stats_window_30_days",
           "s2.recording_failure_keeps_redirect")

    def results(self, bugs):
        v = self.verifier({})
        io_dir = self.dir / ("io-" + "-".join(bugs or ["ok"]))
        io_dir.mkdir()
        io_dir.chmod(0o711)
        pg_bin = v.pg_bin()
        app = [sys.executable, "-I", "/verifier/db_stub.py"] + [a for b in bugs
                                                                for a in ("--bug", b)]
        (io_dir / "spec.json").write_text(json.dumps(
            {"mode": "app", "pgBin": pg_bin, "app": app,
             "env": {"PATH": "/usr/bin:/bin", "SHORTENER_BASE_URL": checks.BASE_URL}}))
        box = harness.Sandbox(v, sandbox.launcher_command(BWRAP, ENV, self.snapshot, io_dir,
                                                          [("ro", v.jars, "/jars")]),
                              "launcher.log")
        try:
            ready = box.wait_for({"postgres-ready", "postgres-failed"}, 60)
            self.assertEqual(ready["event"], "postgres-ready")
            db = Database(pg_bin, io_dir / "pg", ready["port"], io_dir / "pg/server.log")
            client = Client(unix=str(io_dir / "http.sock"), timeout=10, request_seconds=20)
            self.assertIsNone(v.start_app(box, "/jars/candidate.jar", client, "db stub"))
            ctx = checks.Context(client, db=db)
            chosen = [c for c in checks.select([1, 2], storage=True) if c[0] in self.IDS]
            self.assertEqual(len(chosen), len(self.IDS))
            return {r["id"]: r for r in checks.run_list(ctx, chosen)}
        finally:
            box.close(grace=10)

    def test_conforming_store_passes(self):
        good = self.results([])
        self.assertEqual({i: r["result"] for i, r in good.items()},
                         {i: "pass" for i in self.IDS}, good)

    def test_each_bug_fails_its_check(self):
        bad = self.results(["cache_lookup", "window31", "retry_failed", "short_retry"])
        self.assertEqual({i: r["result"] for i, r in bad.items()},
                         {i: "fail" for i in self.IDS}, bad)
        self.assertIn("six insert attempts", bad["s1.collision_retries"]["reason"])
        self.assertIn("app SQL statement", bad["s1.malformed_code_no_query"]["reason"])
        self.assertIn("30 (", bad["s2.stats_window_30_days"]["reason"])
        self.assertIn("exactly 1", bad["s2.recording_failure_keeps_redirect"]["reason"])


def descendants(root):
    """pids of every live process below root (host view)."""
    children = {}
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                fields = Path(f"/proc/{entry}/stat").read_text().rsplit(")", 1)[1].split()
            except OSError:
                continue
            children.setdefault(int(fields[1]), []).append(int(entry))
    out, todo = set(), [root]
    while todo:
        for child in children.get(todo.pop(), []):
            out.add(child)
            todo.append(child)
    return out


def alive(pid):
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return False
    return state != "Z"


def with_marker(marker):
    found = []
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                if marker.encode() in Path(f"/proc/{entry}/cmdline").read_bytes():
                    found.append(int(entry))
            except OSError:
                pass
    return [p for p in found if alive(p)]


@unittest.skipUnless(READY, "needs root, bubblewrap and PostgreSQL server binaries")
class CleanupTests(unittest.TestCase):
    def start(self, bugs=(), timeout=None):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.runs = Path(self.tmp.name) / "runs"
        self.marker = "cleanup-" + uuid.uuid4().hex
        env = dict(ENV)
        if timeout:
            env["VERIFY_TIMEOUT_SECONDS"] = str(timeout)
        return subprocess.Popen([sys.executable, "-I", str(HERE / "drive_harness.py"),
                                 str(self.runs), self.marker, *bugs], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def receipt(self):
        found = list(self.runs.glob("*/receipt.json")) if self.runs.exists() else []
        return json.loads(found[0].read_text()) if found else None

    def wait_for_app(self, proc):
        end = time.monotonic() + 90
        while time.monotonic() < end:
            receipt = self.receipt()
            if receipt and receipt["stages"].get("app") == "passed":
                return
            self.assertIsNone(proc.poll(), "driver exited early")
            time.sleep(0.3)
        self.fail("app never became healthy")

    def assert_clean(self, proc, tree, seconds=60):
        code = proc.wait(seconds)
        proc.stdout.close()
        receipt = self.receipt()
        self.assertEqual((code, receipt["state"]), (2, "blocked"))
        time.sleep(1)
        self.assertTrue(tree, "no sandbox processes were seen")
        self.assertEqual([p for p in tree if alive(p)], [])
        self.assertEqual(with_marker(self.marker), [])
        return receipt

    def interrupt(self, signum):
        proc = self.start()
        self.wait_for_app(proc)
        tree = descendants(proc.pid)
        names = {Path(f"/proc/{p}/comm").read_text().strip() for p in tree if alive(p)}
        self.assertIn("postgres", names)
        self.assertTrue(with_marker(self.marker))
        proc.send_signal(signum)
        receipt = self.assert_clean(proc, tree)
        self.assertIn("terminated", receipt["reason"])

    def test_sigterm_kills_every_descendant(self):
        self.interrupt(signal.SIGTERM)

    def test_sigint_kills_every_descendant(self):
        self.interrupt(signal.SIGINT)

    def test_deadline_kills_a_run_stuck_mid_read(self):
        proc = self.start(bugs=["hang"], timeout=25)
        self.wait_for_app(proc)
        tree = descendants(proc.pid)
        receipt = self.assert_clean(proc, tree, seconds=70)
        self.assertIn("time budget", receipt["reason"])


@unittest.skipUnless(READY, "needs root, bubblewrap and PostgreSQL server binaries")
class ContainedRunTests(unittest.TestCase):
    """B3: a whole run sits in one cgroup; an app that exceeds memory.max is OOM-killed and
    the run does not pass; the cgroup's limits are in the receipt."""

    def test_memory_hog_is_killed_and_the_run_is_not_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            runs = Path(tmp) / "runs"
            env = dict(ENV, VERIFY_MEMORY_MAX=str(768 << 20), VERIFY_TIMEOUT_SECONDS="240")
            done = subprocess.run([sys.executable, "-I", str(HERE / "drive_harness.py"),
                                   str(runs), "hog-" + uuid.uuid4().hex, "hog"], env=env,
                                  capture_output=True, timeout=400)
            (receipt_path,) = list(runs.glob("*/receipt.json"))
            receipt = json.loads(receipt_path.read_text())
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(receipt["state"], "rejected", receipt.get("reason"))
        self.assertEqual(receipt["stages"]["app"], "failed")
        box = receipt["containment"]
        self.assertIn(box["kind"], ("cgroup1", "cgroup2"))
        self.assertEqual(box["memoryMax"], 768 << 20)
        self.assertGreaterEqual(box.get("oomKills", 0), 1)
        for path in box["paths"]:
            self.assertFalse(Path(path).exists())  # removed when the run ended


if __name__ == "__main__":
    unittest.main()
