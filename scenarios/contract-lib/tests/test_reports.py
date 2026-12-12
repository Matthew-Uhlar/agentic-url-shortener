"""Module-test evidence: surefire reports validated whole, reviewer suites required, digests
bound (a candidate-produced or incomplete report cannot certify tests that never ran)."""
import argparse
import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIB = HERE.parent
REPO = LIB.parents[1]
sys.path[:0] = [str(LIB), str(HERE)]

import harness  # noqa: E402

REVIEWER = "dev.shortener.reviewer.ReviewerCodeCollisionTest"
REVIEWER_CASES = ["collisionThenFreeCodeSucceeds", "exhaustedRetriesAnswer503"]


def suite(name, cases, tests=None, failures=0, errors=0, skipped=0, bodies=None, drop=()):
    attrs = {"name": name, "tests": len(cases) if tests is None else tests,
             "failures": failures, "errors": errors, "skipped": skipped}
    head = " ".join(f'{k}="{v}"' for k, v in attrs.items() if k not in drop)
    body = "".join(f'<testcase name="{c}" classname="{name}" time="0.1">'
                   f'{(bodies or {}).get(c, "")}</testcase>' for c in cases)
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<testsuite {head}>{body}</testsuite>\n'


class ValidateReportTests(unittest.TestCase):
    def check(self, text):
        with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False) as f:
            f.write(text)
        try:
            return harness.validate_report(f.name)
        finally:
            Path(f.name).unlink()

    def test_complete_report(self):
        got = self.check(suite("a.B", ["x", "y()"]))
        self.assertEqual((got["suite"], got["tests"], got["cases"]), ("a.B", 2, ["x", "y"]))

    def test_incomplete_or_inconsistent_reports_are_invalid(self):
        bad = [suite("a.B", ["x"], drop=("failures",)),          # attribute missing
               suite("a.B", ["x"], drop=("tests",)),
               suite("a.B", ["x"], tests=5),                     # header claims 5, has 1
               suite("a.B", [], tests=0) .replace("<testsuite", "<testsuites"),
               suite("a.B", ["x"], bodies={"x": "<failure/>"}),  # failure, failures=0
               suite("a.B", ["x"], bodies={"x": "<skipped/>"}),
               suite("a.B", ["x"], tests="-1"),
               '<!DOCTYPE x [<!ENTITY a "b">]><testsuite name="a" tests="0" failures="0" '
               'errors="0" skipped="0"/>',
               "<testsuite"]
        for text in bad:
            with self.subTest(text=text[:80]):
                with self.assertRaises(harness.ReportInvalid):
                    self.check(text)


class ModuleTestGateTests(unittest.TestCase):
    """Verifier.module_tests against hand-made report sets."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.folder = self.dir / "run"
        self.folder.mkdir()
        self.out = self.dir / "out"
        (self.out / "reports").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def gate(self, reports, reviewer=True, exit_code=0):
        shutil.rmtree(self.folder / "surefire", ignore_errors=True)
        shutil.rmtree(self.out / "reports")
        (self.out / "reports").mkdir()
        for name, text in reports.items():
            (self.out / "reports" / name).write_text(text)
        receipt = {"state": "running", "stages": {"moduleTests": "pending"}}
        v = harness.Verifier({}, REPO, {}, LIB, argparse.Namespace(), self.folder, receipt, {})
        v.reviewer_suites = {REVIEWER: REVIEWER_CASES} if reviewer else {}
        try:
            v.module_tests({"event": "tested", "exit": exit_code}, self.out)
            return "passed", receipt
        except harness.Outcome as outcome:
            return outcome.reason, receipt

    def reviewer_report(self, **kw):
        return {f"TEST-{REVIEWER}.xml": suite(REVIEWER, REVIEWER_CASES, **kw)}

    def test_passing_reports_with_reviewer_suite_are_bound_by_digest(self):
        reports = {"TEST-a.B.xml": suite("a.B", ["x", "y"]), **self.reviewer_report()}
        state, receipt = self.gate(reports)
        self.assertEqual(state, "passed")
        tests = receipt["moduleTests"]
        self.assertEqual((tests["run"], tests["suites"]), (4, 2))
        self.assertEqual(tests["reviewerSuites"], {REVIEWER: "passed"})
        for name, text in reports.items():
            self.assertEqual(tests["reportsSha256"][name],
                             hashlib.sha256(text.encode()).hexdigest())
            self.assertEqual((self.folder / "surefire" / name).read_text(), text)

    def test_missing_reviewer_suite_is_rejected(self):
        # e.g. a candidate pom that excludes dev.shortener.reviewer from surefire
        state, receipt = self.gate({"TEST-a.B.xml": suite("a.B", ["x"])})
        self.assertIn("reviewer-owned suite", state)
        self.assertEqual(receipt["moduleTests"]["reviewerSuites"], {REVIEWER: "absent"})

    def test_reviewer_suite_with_other_cases_is_rejected(self):
        forged = {f"TEST-{REVIEWER}.xml": suite(REVIEWER, ["somethingElse"])}
        self.assertIn("reviewer-owned suite", self.gate(forged)[0])

    def test_header_only_report_is_rejected(self):
        # The old reader accepted a suite header and defaulted missing counts to zero.
        header = ('<?xml version="1.0"?><testsuite name="a.B" tests="3">'
                  '</testsuite>')
        state, _ = self.gate({"TEST-a.B.xml": header, **self.reviewer_report()})
        self.assertIn("invalid surefire report", state)

    def test_skipped_or_failed_or_empty_is_rejected(self):
        self.assertIn("skipped", self.gate(self.reviewer_report(
            skipped=1, bodies={REVIEWER_CASES[0]: "<skipped/>"}))[0])
        self.assertIn("failed", self.gate(self.reviewer_report(
            failures=1, bodies={REVIEWER_CASES[0]: "<failure/>"}))[0])

    def test_no_reports_at_all_is_rejected(self):
        self.assertIn("no test reports", self.gate({}, reviewer=False)[0])


class ReviewerInstallTests(unittest.TestCase):
    def test_reviewer_sources_are_installed_and_hashed_per_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp) / "tree"
            tree.mkdir()
            receipt = {"state": "running", "stages": {}, "trustedFilesSha256": {}}
            v = harness.Verifier({}, REPO, {}, LIB, argparse.Namespace(), Path(tmp), receipt,
                                 {"stages": [1, 2]})
            v.install_reviewer_tests(tree)
            source = LIB / "reviewer-tests/stage1/ReviewerCodeCollisionTest.java"
            dest = tree / harness.REVIEWER_DEST / source.name
            self.assertEqual(dest.read_bytes(), source.read_bytes())
            key = "scenarios/contract-lib/reviewer-tests/stage1/ReviewerCodeCollisionTest.java"
            self.assertEqual(receipt["trustedFilesSha256"][key],
                             hashlib.sha256(source.read_bytes()).hexdigest())
            self.assertEqual(v.reviewer_suites, {REVIEWER: REVIEWER_CASES})
            # the reserved path is occupied (cannot happen after admission): blocked
            with self.assertRaises(harness.Outcome):
                v.install_reviewer_tests(tree)


if __name__ == "__main__":
    unittest.main()
