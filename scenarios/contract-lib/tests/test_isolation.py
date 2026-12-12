"""Fail-closed isolation, what the sandboxes can see, artifact import, the watchdog."""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
LIB = HERE.parent
sys.path[:0] = [str(LIB), str(HERE)]

import containment  # noqa: E402
import harness  # noqa: E402
import importer  # noqa: E402
import launcher  # noqa: E402
import sandbox  # noqa: E402
from test_receipt import FakeRepo  # noqa: E402

ENV = harness.clean_env()
BWRAP = sandbox.find_bwrap(ENV)
CAN_SANDBOX = bool(BWRAP) and os.geteuid() == 0 and sandbox.probe(BWRAP, ENV)


def can_contain():
    try:
        group = containment.create({"memoryMax": 64 << 20, "pidsMax": 64, "cpus": 1})
    except containment.Unavailable:
        return False
    group.close()
    return True


CAN_CONTAIN = os.geteuid() == 0 and can_contain()
SENTINEL = "SYNTHETIC-MAVEN-INSTALL-SECRET-77"


class FailClosedTests(unittest.TestCase):
    """No sandbox -> blocked before any candidate code; there is no unsandboxed fallback."""

    def run_without(self, **patches):
        started = []
        real_popen = subprocess.Popen

        def spy(argv, *args, **kwargs):
            started.append([str(a) for a in argv])
            return real_popen(argv, *args, **kwargs)

        with FakeRepo() as repo, mock.patch.object(subprocess, "Popen", spy), \
                mock.patch.dict(os.environ, {}, clear=False) as env:
            env.pop("WORKFLOW_REQUIRE_SANDBOX", None)
            with mock.patch.multiple(sandbox, **patches):
                code, receipt, _ = repo.main(repo.proposal())
        return code, receipt, started

    def assert_blocked_before_build(self, code, receipt, started):
        self.assertEqual((code, receipt["state"]), (2, "blocked"))
        self.assertEqual(receipt["stages"]["admission"], "passed")
        self.assertEqual(receipt["stages"]["build"], "pending")
        self.assertEqual(receipt["isolation"], "unavailable")
        self.assertIn("nothing was built", receipt["reason"])
        for argv in started:
            joined = " ".join(argv)
            self.assertNotIn("mvn", joined)
            self.assertNotIn("java", joined)
            self.assertNotIn("launcher.py", joined)

    def test_bwrap_missing(self):
        self.assert_blocked_before_build(*self.run_without(find_bwrap=lambda env: None))

    def test_probe_fails(self):
        self.assert_blocked_before_build(*self.run_without(probe=lambda b, e: False))


class SandboxArgvTests(unittest.TestCase):
    def test_no_host_settings_whole_etc_or_opt(self):
        with tempfile.TemporaryDirectory() as home:
            (Path(home) / ".m2/repository").mkdir(parents=True)
            (Path(home) / ".m2/settings.xml").write_text("<settings/>")
            env = dict(ENV, HOME=home)
            argv = sandbox.command("/usr/bin/bwrap", env,
                                   [("ro", sandbox.m2_repository(env), sandbox.M2_REPO)],
                                   ["/bin/true"])
        pairs = list(zip(argv, argv[1:], argv[2:]))
        sources = [src for flag, src, _ in pairs if flag in ("--ro-bind", "--bind")]
        self.assertNotIn("/etc", sources)
        self.assertNotIn("/opt", sources)
        self.assertFalse(any(s.endswith("settings.xml") for s in sources))
        self.assertFalse(any(s.startswith(home) and not s.endswith("/.m2/repository")
                             for s in sources))
        self.assertIn("/etc/passwd", sources)


@unittest.skipUnless(CAN_SANDBOX, "needs root and a working bubblewrap")
class SandboxVisibilityTests(unittest.TestCase):
    def test_synthetic_credentials_are_not_readable_inside(self):
        with tempfile.TemporaryDirectory() as home:
            os.chmod(home, 0o755)
            m2 = Path(home) / ".m2"
            (m2 / "repository/org/x").mkdir(parents=True)
            (m2 / "repository/org/x/a.pom").write_text("<project/>")
            (m2 / "settings.xml").write_text("<password>SYNTHETIC-SECRET-42</password>")
            (m2 / "settings-security.xml").write_text("SYNTHETIC-SECRET-42")
            env = dict(ENV, HOME=home)
            script = (f"cat {home}/.m2/settings.xml {home}/.m2/settings-security.xml "
                      "/m2repo/../settings.xml; ls -a /m2repo /etc /opt; "
                      "grep -rl SYNTHETIC-SECRET-42 /etc /opt /m2repo /tmp /w /root 2>/dev/null; "
                      "cat /m2repo/org/x/a.pom; touch /m2repo/new && echo WRITABLE")
            argv = sandbox.command(BWRAP, env, [("ro", m2 / "repository", sandbox.M2_REPO)],
                                   ["/bin/sh", "-c", script])
            done = subprocess.run(argv, capture_output=True, text=True, timeout=120)
        out = done.stdout
        self.assertNotIn("SYNTHETIC-SECRET-42", out)
        self.assertIn("<project/>", out)  # the dependency cache itself is readable
        self.assertNotIn("WRITABLE", out)
        self.assertNotIn("shadow", out)  # only the listed /etc files exist


@unittest.skipUnless(CAN_SANDBOX, "needs root and a working bubblewrap")
class MavenInstallationTests(unittest.TestCase):
    """B2: only bin/, boot/, lib/ of the Maven home and a generated conf/ are visible."""

    def fake_maven(self, root):
        home = Path(root) / "opt" / "apache-maven-9.9.9"
        for name in ("bin", "boot", "lib", "conf/logging"):
            (home / name).mkdir(parents=True)
        (home / "bin/mvn").write_text("#!/bin/sh\necho fake-mvn\n")
        (home / "bin/mvn").chmod(0o755)
        (home / "boot/plexus-classworlds-2.9.0.jar").write_bytes(b"jar")
        (home / "lib/maven-resolver-api-1.9.24.jar").write_bytes(b"jar")
        (home / "conf/settings.xml").write_text(f"<settings><servers><server><password>"
                                                f"{SENTINEL}</password></server></servers>"
                                                "</settings>")
        (home / "conf/settings-security.xml").write_text(SENTINEL)
        (home / "README.txt").write_text(SENTINEL)
        for path in [Path(root), *Path(root).rglob("*")]:
            path.chmod(0o755 if path.is_dir() or path.name == "mvn" else 0o644)
        return home

    def test_installation_settings_are_unreadable_inside_the_build_sandbox(self):
        # Outside /tmp (the sandbox's own tmpfs would hide it) like a real /opt install.
        with tempfile.TemporaryDirectory(dir="/var/tmp") as tmp:
            os.chmod(tmp, 0o755)
            home = self.fake_maven(tmp)
            conf = sandbox.write_maven_conf(Path(tmp) / "generated-conf")
            env = dict(ENV, PATH=f"{home}/bin:/usr/bin:/bin")
            self.assertEqual(sandbox.maven_home(env), str(home))
            script = (f"cat {home}/conf/settings.xml {home}/conf/settings-security.xml "
                      f"{home}/README.txt; ls -a {home} {home}/conf {home}/lib; "
                      f"{home}/bin/mvn; grep -rl {SENTINEL} {home} /tmp /w /etc 2>/dev/null; "
                      "echo END")
            argv = sandbox.command(BWRAP, env, [], ["/bin/sh", "-c", script], maven_conf=conf)
            done = subprocess.run(argv, capture_output=True, text=True, timeout=120)
            sources = [b for a, b in zip(argv, argv[1:]) if a in ("--ro-bind", "--bind")]
        out = done.stdout
        self.assertIn("END", out)
        self.assertNotIn(SENTINEL, out)
        self.assertIn("fake-mvn", out)  # the runtime itself is there
        self.assertIn("maven-resolver-api-1.9.24.jar", out)
        self.assertIn("<offline>true</offline>", out)  # the generated settings instead
        self.assertNotIn(str(home), sources)  # never the whole installation
        self.assertNotIn(str(home / "conf"), sources)

    def test_app_sandbox_has_no_maven_at_all(self):
        home = sandbox.maven_home(ENV)
        argv = sandbox.command(BWRAP, ENV, [], ["/bin/true"])
        if home and not home.startswith("/usr/"):
            self.assertFalse(any(a.startswith(home) for a in argv))

    def test_real_maven_runs_with_the_generated_conf(self):
        home = sandbox.maven_home(ENV)
        if not home:
            self.skipTest("no mvn")
        with tempfile.TemporaryDirectory() as tmp:
            os.chmod(tmp, 0o755)
            conf = sandbox.write_maven_conf(Path(tmp) / "conf")
            java_home = os.path.realpath(ENV.get("JAVA_HOME") or "/usr/lib/jvm/default-java")
            script = (f"cat {home}/conf/settings.xml; echo; JAVA_HOME={java_home} "
                      f"MAVEN_SKIP_RC=1 {home}/bin/mvn -v")
            argv = sandbox.command(BWRAP, ENV, [], ["/bin/sh", "-c", script], maven_conf=conf)
            done = subprocess.run(argv, capture_output=True, text=True, timeout=120)
        self.assertTrue(done.stdout.startswith(sandbox.EMPTY_SETTINGS.strip()), done.stdout)
        self.assertIn("Apache Maven", done.stdout)


class ResolverFlagsTests(unittest.TestCase):
    """Resolver locks stay in-process for package and test (read-only /m2repo)."""

    def test_both_invocations_use_local_rwlocks_and_static_names(self):
        argv = launcher.maven_argv({"mvn": "/opt/m/bin/mvn", "repo": "/m2repo"}, "/w/s.xml")
        self.assertIn("-Daether.syncContext.named.factory=rwlock-local", argv)
        self.assertIn("-Daether.syncContext.named.nameMapper=static", argv)
        source = (LIB / "launcher.py").read_text()
        self.assertEqual(source.count("= maven_argv(spec, settings)"), 1)
        self.assertIn('[*mvn, "-DskipTests", "package"]', source)
        self.assertIn('[*mvn, *TEST_FLAGS, "test"]', source)

    def test_toolchain_records_maven_and_resolver(self):
        found = harness.maven_identity(ENV)
        if not sandbox.maven_home(ENV):
            self.skipTest("no mvn")
        self.assertTrue(found["maven"].startswith("Apache Maven "), found)
        self.assertRegex(found["mavenResolver"], r"^\d+\.\d+\.\d+")


class ContainmentTests(unittest.TestCase):
    """B3: one cgroup with memory/pids/cpu limits around every sandbox of a run."""

    def test_unavailable_containment_blocks_before_any_build(self):
        if not CAN_SANDBOX:
            self.skipTest("needs root and bubblewrap (isolation is checked first)")
        started = []

        def no_cgroup(*_a, **_k):
            raise containment.Unavailable("no writable cgroup (test)")

        def configure(verifier):
            verifier.make_containment = no_cgroup
            verifier.sandboxed_build = lambda *a, **k: started.append(a)

        with FakeRepo() as repo:
            code, receipt, _ = repo.main(repo.proposal(), configure=configure)
        self.assertEqual((code, receipt["state"]), (2, "blocked"))
        self.assertEqual(receipt["containment"]["kind"], "unavailable")
        self.assertIn("containment", receipt["reason"])
        self.assertEqual(receipt["stages"]["build"], "pending")
        self.assertEqual(started, [])

    def test_v2_limits_are_written_and_read_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cg/user/me").mkdir(parents=True)
            (root / "cg/user/me/cgroup.controllers").write_text("cpu memory pids io\n")
            (root / "cg/user/me/cgroup.subtree_control").write_text("")
            (root / "self.cgroup").write_text("0::/user/me\n")
            (root / "mountinfo").write_text(
                f"30 1 0:26 / {root}/cg rw,nosuid - cgroup2 cgroup2 rw\n")
            group = containment.create({"memoryMax": 1 << 30, "pidsMax": 512, "cpus": 2},
                                       name="verify-test", proc=root / "self.cgroup",
                                       mountinfo=root / "mountinfo")
            child = root / "cg/user/me/verify-test"
            self.assertEqual(group.kind, "cgroup2")
            self.assertEqual((child / "memory.max").read_text(), str(1 << 30))
            self.assertEqual((child / "pids.max").read_text(), "512")
            self.assertEqual((child / "cpu.max").read_text(), "200000 100000")
            self.assertIn("+memory", (root / "cg/user/me/cgroup.subtree_control").read_text())

    def test_no_controllers_anywhere_is_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cg").mkdir()
            (root / "cg/cgroup.controllers").write_text("hugetlb\n")
            (root / "cg/cgroup.subtree_control").write_text("")
            (root / "self.cgroup").write_text("0::/\n")
            (root / "mountinfo").write_text(f"30 1 0:26 / {root}/cg rw - cgroup2 cgroup2 rw\n")
            with self.assertRaisesRegex(containment.Unavailable, "memory"):
                containment.create(proc=root / "self.cgroup", mountinfo=root / "mountinfo")

    @unittest.skipUnless(CAN_CONTAIN and CAN_SANDBOX, "needs root, bwrap and a writable cgroup")
    def test_real_limits_and_a_memory_hog_is_killed(self):
        group = containment.create({"memoryMax": 96 << 20, "pidsMax": 200, "cpus": 1})
        try:
            info = group.describe()
            self.assertEqual((info["memoryMax"], info["pidsMax"], info["cpus"]),
                             (96 << 20, 200, 1))
            hog = "x = []\nwhile True:\n    x.append(bytearray(16 << 20))\n"
            argv = sandbox.command(BWRAP, ENV, [], [os.path.realpath(sys.executable), "-I",
                                                    "-c", hog])
            proc = subprocess.Popen(argv, preexec_fn=group.enter, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
            self.assertNotEqual(proc.wait(60), 0)
            self.assertGreaterEqual(group.stats().get("oomKills", 0), 1)
            # pids.max holds for everything in the group
            fork = sandbox.command(BWRAP, ENV, [], ["/bin/sh", "-c",
                                                    "for i in $(seq 400); do sleep 5 & done; "
                                                    "wait"])
            done = subprocess.run(fork, preexec_fn=group.enter, capture_output=True,
                                  text=True, timeout=60)
            self.assertIn("fork", (done.stderr + done.stdout).lower())
        finally:
            group.close()
        for path in group.dirs.values():
            self.assertFalse(path.exists())


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "tree"
        (self.root / "shortener/target").mkdir(parents=True)
        self.dest = Path(self.tmp.name) / "trusted"
        self.dest.mkdir()
        self.outside = Path(self.tmp.name) / "outside"
        (self.outside / "target").mkdir(parents=True)
        (self.outside / "target/app.jar").write_bytes(b"EVIL")

    def tearDown(self):
        self.tmp.cleanup()

    def imp(self, rel="shortener/target/app.jar", cap=1024):
        return importer.import_file(str(self.root), rel, str(self.dest / "app.jar"), cap)

    def test_regular_file_is_copied_and_hashed(self):
        (self.root / "shortener/target/app.jar").write_bytes(b"JAR")
        sha, size = self.imp()
        self.assertEqual((sha, size), (importer.sha256_file(self.dest / "app.jar"), 3))
        self.assertEqual((self.dest / "app.jar").read_bytes(), b"JAR")

    def test_symlinked_jar_is_refused(self):
        os.symlink(self.outside / "target/app.jar", self.root / "shortener/target/app.jar")
        with self.assertRaises(importer.ImportRefused):
            self.imp()
        self.assertFalse((self.dest / "app.jar").exists())

    def test_symlinked_parent_directory_is_refused(self):
        shutil.rmtree(self.root / "shortener/target")
        os.symlink(self.outside / "target", self.root / "shortener/target")
        with self.assertRaises(importer.ImportRefused):
            self.imp()
        shutil.rmtree(self.root / "shortener")
        os.symlink(self.outside, self.root / "shortener")
        with self.assertRaises(importer.ImportRefused):
            self.imp()

    def test_oversized_and_non_regular_are_refused(self):
        (self.root / "shortener/target/app.jar").write_bytes(b"x" * 2048)
        with self.assertRaises(importer.ImportRefused):
            self.imp()
        os.unlink(self.root / "shortener/target/app.jar")
        os.mkfifo(self.root / "shortener/target/app.jar")
        with self.assertRaises(importer.ImportRefused):
            self.imp()
        with self.assertRaises(importer.ImportRefused):
            self.imp("shortener/../outside/target/app.jar")


class WatchdogTests(unittest.TestCase):
    def test_kills_tracked_groups_and_the_target_after_the_deadline(self):
        target = subprocess.Popen(["sleep", "60"], start_new_session=True)
        group = subprocess.Popen(["sh", "-c", "sleep 60 & sleep 60"], start_new_session=True)
        with mock.patch("os.getpid", return_value=target.pid):
            dog = harness.Watchdog(1.0)
        dog.track(group.pid)
        self.assertEqual(target.wait(10), -signal.SIGKILL)
        self.assertEqual(group.wait(10), -signal.SIGKILL)
        dog.close()

    def test_exits_quietly_when_the_verifier_finishes(self):
        target = subprocess.Popen(["sleep", "60"], start_new_session=True)
        with mock.patch("os.getpid", return_value=target.pid):
            dog = harness.Watchdog(1.0)
        dog.close()
        time.sleep(1.5)
        self.assertIsNone(target.poll())
        target.kill()
        target.wait()


if __name__ == "__main__":
    unittest.main()
