"""Fast checks for the demo tools. Run from the repository root with unittest discover."""
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import run
import smoke


class StartupTests(unittest.TestCase):
    def test_service_settings_are_not_inherited(self):
        variables = ("SHORTENER_DB_URL", "WORKFLOW_DB_URL", "SPRING_DATASOURCE_URL",
                     "SPRING_APPLICATION_JSON", "PGHOST", "PGPASSWORD", "JAVA_TOOL_OPTIONS")
        with patch.dict(os.environ, {k: "sentinel" for k in variables}):
            self.assertTrue(set(run.clean_env()).isdisjoint(variables))

    def test_bad_postgres_path_stops_before_building(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, PG_BINDIR=folder):
            with self.assertRaisesRegex(smoke.DemoError, "PG_BINDIR"):
                run.postgres_bin()

    def test_port_conflict_reports_an_alternative(self):
        with socket.socket() as listener:
            listener.bind((smoke.HOST, 0))
            with self.assertRaisesRegex(smoke.DemoError, "port 0"):
                run.available_port(listener.getsockname()[1])

    def test_incomplete_migrations_prevent_readiness(self):
        with patch.object(run, "process"), patch.object(run, "ready"), \
                patch.object(run, "sql", return_value="1\n2"):
            with self.assertRaisesRegex(smoke.DemoError, "migration"):
                with run.serve(Path("."), Path("app.jar"), Path("."), (5432, "test"), 8080):
                    self.fail("Incomplete Flyway history was accepted.")

    def test_process_stops_when_a_check_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(smoke.DemoError, "interrupted"):
                with run.process(Path(folder), "test", [sys.executable, "-c", "import time;time.sleep(20)"],
                                 run.clean_env(), signal.SIGTERM) as child:
                    raise smoke.DemoError("interrupted")
            self.assertIsNotNone(child.poll())

    def test_allowlisted_container_inputs_reconstruct_the_spring_tree(self):
        # Check the Docker build context in isolation from the rest of the checkout.
        folder = Path(__file__).resolve().parent
        rules = (folder / "Dockerfile.dockerignore").read_text().splitlines()
        self.assertEqual(rules[0], "**")
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            for rule in rules[1:]:
                self.assertTrue(rule.startswith(("!scenarios/", "!docs/")))
                for original in run.ROOT.glob(rule[1:]):
                    target = root / original.relative_to(run.ROOT)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(original, target)
            subprocess.run([sys.executable, "-B", "scenarios/analytics-v2/build.py",
                            "policy-and-expiry", "app"], cwd=root, check=True, stdout=subprocess.DEVNULL)
            module = root / "app/shortener"
            self.assertIn("<tomcat.version>11.0.30</tomcat.version>", (module / "pom.xml").read_text())
            self.assertEqual(len(list((module / "src/main/resources/db/migration").glob("V*.sql"))), 3)


class MeasurementTests(unittest.TestCase):
    def test_bounds_checked_before_contacting_any_service(self):
        for args in [(0, 1, 1), (8080, 1, 2), (8080, 2001, 1), (8080, 200, 17)]:
            with self.subTest(args=args), self.assertRaises(smoke.DemoError):
                smoke.check(*args)

    def test_nearest_rank(self):
        self.assertEqual(smoke.percentile(list(range(1, 201)), 0.95), 190)

    @patch("smoke.call", return_value={"code": "abc1234", "totalClicks": 2})
    def test_a_counted_head_cannot_pass(self, _):
        with self.assertRaisesRegex(smoke.DemoError, "recorded clicks"):
            smoke.clicks(8080, "abc1234", 1)

    @patch("smoke.call", return_value={"code": "abc1234", "totalClicks": 1})
    @patch("smoke.monotonic", side_effect=[0.0, 11.0])
    def test_lost_clicks_cannot_pass(self, *_):
        with self.assertRaisesRegex(smoke.DemoError, "recorded clicks"):
            smoke.clicks(8080, "abc1234", 2)


if __name__ == "__main__":
    unittest.main()
