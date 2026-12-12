"""smoke.py shares the verifier's interrupt handling: on its time budget, SIGTERM or SIGINT
it always writes smoke.json (state blocked), exits 2 and leaves no process behind."""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIB = HERE.parent
REPO = LIB.parents[1]
sys.path[:0] = [str(LIB), str(HERE)]

from test_launcher import READY, alive, descendants  # noqa: E402

TREE = REPO / "scenarios" / "brownfield-click-analytics" / "baseline"  # a real, slow build


@unittest.skipUnless(READY, "needs root, bubblewrap and PostgreSQL server binaries")
class SmokeInterruptTests(unittest.TestCase):
    def start(self, budget):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "out"
        env = {k: os.environ[k] for k in ("PATH", "LC_ALL", "HOME", "JAVA_HOME")
               if k in os.environ}
        env["VERIFY_TIMEOUT_SECONDS"] = str(budget)
        return subprocess.Popen([sys.executable, "-I", str(LIB / "smoke.py"), str(TREE),
                                 str(self.out), "brownfield-click-analytics"], env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT)

    def watch(self, proc, seconds):
        """Every descendant seen while the smoke runs for `seconds`."""
        seen, end = set(), time.monotonic() + seconds
        while time.monotonic() < end and proc.poll() is None:
            seen |= descendants(proc.pid)
            time.sleep(0.2)
        return seen

    def assert_blocked(self, proc, seen, reason):
        code = proc.wait(90)
        proc.stdout.close()
        self.assertEqual(code, 2)
        verdict = json.loads((self.out / "smoke.json").read_text())
        self.assertEqual(verdict["state"], "blocked")
        self.assertIn(reason, verdict["reason"])
        time.sleep(1)
        self.assertTrue(seen, "no sandbox process was ever seen")
        self.assertEqual([p for p in seen if alive(p)], [])

    def test_time_budget_writes_a_blocked_verdict(self):
        proc = self.start(budget=6)
        seen = self.watch(proc, 30)
        self.assert_blocked(proc, seen, "budget")

    def test_sigterm_mid_build_writes_a_blocked_verdict(self):
        proc = self.start(budget=300)
        seen = self.watch(proc, 4)
        self.assertIsNone(proc.poll())
        proc.send_signal(signal.SIGTERM)
        seen |= self.watch(proc, 1)
        self.assert_blocked(proc, seen, "terminated")


if __name__ == "__main__":
    unittest.main()
