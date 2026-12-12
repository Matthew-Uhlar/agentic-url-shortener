"""check-evidence.py: every trustedFilesSha256 entry must match the checkout's bytes."""
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "check-evidence.py"


def sha(data):
    return hashlib.sha256(data).hexdigest()


class CheckEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.repo = self.dir / "repo"
        (self.repo / "scenarios/contract-lib").mkdir(parents=True)
        self.lib = self.repo / "scenarios/contract-lib/harness.py"
        self.lib.write_bytes(b"print('v1')\n")
        self.evidence = self.dir / "evidence/greenfield"
        self.evidence.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def write_receipt(self, trusted, good_sum=True):
        data = (json.dumps({"state": "verified", "trustedFilesSha256": trusted}) + "\n").encode()
        (self.evidence / "receipt.json").write_bytes(data)
        (self.evidence / "receipt.sha256").write_text(
            (sha(data) if good_sum else "0" * 64) + "  receipt.json\n")

    def run_check(self):
        done = subprocess.run([sys.executable, "-I", str(SCRIPT), "--repo", str(self.repo),
                               str(self.dir / "evidence")], capture_output=True, text=True)
        return done.returncode, done.stdout

    def test_matching_receipt_passes(self):
        self.write_receipt({"scenarios/contract-lib/harness.py": sha(self.lib.read_bytes())})
        self.assertEqual(self.run_check()[0], 0)

    def test_changed_file_fails(self):
        self.write_receipt({"scenarios/contract-lib/harness.py": sha(self.lib.read_bytes())})
        self.lib.write_bytes(b"print('v2')\n")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("harness.py: sha256", out)

    def test_missing_or_escaping_file_fails(self):
        self.write_receipt({"scenarios/contract-lib/gone.py": "0" * 64,
                            "../outside.py": "0" * 64})
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("missing", out)
        self.assertIn("outside", out)

    def test_tampered_receipt_digest_fails(self):
        self.write_receipt({"scenarios/contract-lib/harness.py": sha(self.lib.read_bytes())},
                           good_sum=False)
        self.assertEqual(self.run_check()[0], 1)

    def test_missing_checksum_is_refused(self):
        self.write_receipt({"scenarios/contract-lib/harness.py": sha(self.lib.read_bytes())})
        (self.evidence / "receipt.sha256").unlink()
        self.assertEqual(self.run_check()[0], 1)

    def test_report_and_check_bytes_are_verified(self):
        self.write_receipt({"scenarios/contract-lib/harness.py": sha(self.lib.read_bytes())})
        receipt = self.evidence / "receipt.json"
        obj = json.loads(receipt.read_bytes())
        checks = self.evidence / "checks.json"
        checks.write_bytes(b"[]")
        reports = self.evidence / "surefire"
        reports.mkdir()
        report = reports / "TEST-example.xml"
        report.write_bytes(b"<testsuite/>")
        obj["checksSha256"] = sha(checks.read_bytes())
        obj["moduleTests"] = {"reportsSha256": {report.name: sha(report.read_bytes())}}
        receipt.write_text(json.dumps(obj))
        (self.evidence / "receipt.sha256").write_text(sha(receipt.read_bytes()))
        self.assertEqual(self.run_check()[0], 0)
        report.write_bytes(b"changed")
        checks.unlink()
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("surefire", out)
        self.assertIn("checks.json", out)

    def test_completed_stages_require_their_artifacts(self):
        self.write_receipt({"scenarios/contract-lib/harness.py": sha(self.lib.read_bytes())})
        receipt = self.evidence / "receipt.json"
        obj = json.loads(receipt.read_bytes())
        obj.update(caseCount=1, stages={"moduleTests": "passed"})
        receipt.write_text(json.dumps(obj))
        (self.evidence / "receipt.sha256").write_text(sha(receipt.read_bytes()))
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("checks.json", out)
        self.assertIn("report manifest", out)

    def test_no_receipts_is_a_usage_error(self):
        self.assertEqual(self.run_check()[0], 2)


if __name__ == "__main__":
    unittest.main()
