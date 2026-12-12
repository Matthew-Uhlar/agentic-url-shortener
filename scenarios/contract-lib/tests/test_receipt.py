"""Receipt writer, terminal states and exit codes of the verifier entry points."""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
LIB = HERE.parent
REPO = LIB.parents[1]
sys.path[:0] = [str(LIB), str(HERE)]

import harness  # noqa: E402
import sandbox  # noqa: E402
from test_admission import GOOD, POM, add_file  # noqa: E402

PROFILE = {"scenario": "greenfield-shortener-core", "verifier": "verify"}
IN_SCOPE = (GOOD.replace("docs/shortener/NOTES.md", "docs/shortener/README.md"))


def sha(data):
    return hashlib.sha256(data).hexdigest()


class FakeRepo:
    """A throwaway repo root holding one scenario (real scenario.json, tiny baseline)."""

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.root = self.dir / "repo"
        scenario = self.root / "scenarios" / PROFILE["scenario"]
        scenario.mkdir(parents=True)
        shutil.copyfile(REPO / "scenarios" / PROFILE["scenario"] / "scenario.json",
                        scenario / "scenario.json")
        self.requirement = scenario / "requirement.md"
        self.requirement.write_bytes(b"# requirement\n")
        self.baseline = scenario / "baseline"
        (self.baseline / "shortener").mkdir(parents=True)
        (self.baseline / "shortener/pom.xml").write_text(POM)
        self.runs = self.dir / "runs"
        return self

    def __exit__(self, *exc):
        self.tmp.cleanup()

    def proposal(self, **record):
        record.setdefault("fixture", PROFILE["scenario"])
        record.setdefault("candidateDiff", IN_SCOPE)
        path = self.dir / "proposal.json"
        path.write_text(json.dumps(record))
        return path

    def main(self, proposal, extra=(), configure=None, root=None, profile=PROFILE):
        argv = [str(proposal), "--runs", str(self.runs), *extra]
        with mock.patch("sys.stdout"):
            code = harness.main(profile, root or self.root, {"x": "0" * 64}, LIB, argv,
                                configure)
        (folder,) = list(self.runs.iterdir())
        data = (folder / "receipt.json").read_bytes()
        assert (folder / "receipt.sha256").read_text() == sha(data) + "  receipt.json\n"
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
        receipt = json.loads(data)
        assert receipt["runId"] == folder.name and "finishedAt" in receipt
        assert code == harness.EXIT[receipt["state"]]
        assert receipt["fixture"] == profile["scenario"]
        return code, receipt, folder


class ReceiptWriterTests(unittest.TestCase):
    def test_digest_file_only_when_final(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            receipt = {"schema": 2, "state": "running"}
            harness.save_receipt(folder, receipt)
            self.assertTrue((folder / "receipt.json").is_file())
            self.assertFalse((folder / "receipt.sha256").exists())
            self.assertFalse((folder / "receipt.tmp").exists())
            receipt["state"] = "rejected"
            data = harness.save_receipt(folder, receipt)
            self.assertEqual((folder / "receipt.json").read_bytes(), data)
            self.assertEqual((folder / "receipt.sha256").read_text(),
                             sha(data) + "  receipt.json\n")
            self.assertEqual(json.loads(data)["state"], "rejected")

    def test_exit_codes(self):
        self.assertEqual(harness.EXIT, {"verified": 0, "rejected": 1, "blocked": 2})


class MainTests(unittest.TestCase):
    def setUp(self):
        self.repo = FakeRepo().__enter__()
        self.addCleanup(self.repo.__exit__)

    def test_wrong_fixture_is_rejected(self):
        code, receipt, _ = self.repo.main(self.repo.proposal(fixture="ambiguous-safer-links"))
        self.assertEqual((code, receipt["state"]), (1, "rejected"))
        self.assertEqual(receipt["stages"]["admission"], "failed")
        self.assertIn("fixture", receipt["reason"])

    def test_requirement_digest_from_repo_not_proposal(self):
        good = sha(self.repo.requirement.read_bytes())
        code, receipt, _ = self.repo.main(self.repo.proposal(requirementSha256="f" * 64))
        self.assertEqual(code, 1)
        self.assertEqual(receipt["requirementSha256"], good)
        self.assertIn("requirement digest", receipt["reason"])

    def test_path_escape_and_out_of_scope_are_rejected(self):
        code, receipt, _ = self.repo.main(self.repo.proposal(
            candidateDiff=add_file("runner/x.py", "x")))
        self.assertEqual((code, receipt["stages"]["admission"]), (1, "failed"))

    def test_out_of_target_paths_is_rejected(self):
        code, receipt, _ = self.repo.main(self.repo.proposal(candidateDiff=GOOD))  # NOTES.md
        self.assertEqual((code, receipt["stages"]["admission"]), (1, "failed"))
        self.assertIn("targetPaths", receipt["reason"])

    def test_missing_requirement_is_blocked(self):
        self.repo.requirement.unlink()
        code, receipt, _ = self.repo.main(self.repo.proposal())
        self.assertEqual((code, receipt["state"]), (2, "blocked"))
        self.assertIsNone(receipt["requirementSha256"])

    def test_answer_on_unambiguous_scenario_is_rejected(self):
        code, receipt, _ = self.repo.main(self.repo.proposal(), ["--answer", "policy-only"])
        self.assertEqual((code, receipt["stages"]["admission"]), (1, "failed"))

    def test_admitted_files_recorded_even_when_blocked_later(self):
        with mock.patch.object(sandbox, "find_bwrap", return_value=None):
            code, receipt, folder = self.repo.main(self.repo.proposal())
        self.assertEqual((code, receipt["state"]), (2, "blocked"))
        admitted = receipt["admittedFiles"]
        self.assertEqual(len(admitted), 3)
        for path, digest in admitted.items():
            self.assertEqual(sha((folder / "files" / path).read_bytes()), digest)
        lines = "".join(f"{p}\0{d}\n" for p, d in sorted(admitted.items()))
        self.assertEqual(receipt["candidateSha256"], sha(lines.encode()))
        self.assertEqual(receipt["patchSha256"], sha((folder / "candidate.patch").read_bytes()))
        self.assertEqual(len(receipt["baselineManifestSha256"]), 64)

    def test_ambiguous_verifier_mismatch_is_rejected_before_build(self):
        profile = {"scenario": "ambiguous-safer-links", "verifier": "verify", "expiry": True}
        proposal = self.repo.proposal(fixture="ambiguous-safer-links")
        code, receipt, _ = self.repo.main(proposal, ["--answer", "policy-only"], root=REPO,
                                          profile=profile)
        self.assertEqual((code, receipt["state"]), (1, "rejected"))
        self.assertIn("requires scenarios/ambiguous-safer-links/contract/verify-policy-only",
                      receipt["reason"])
        self.assertEqual(receipt["stages"]["build"], "pending")
        self.assertNotIn("patchSha256", receipt)


class AnswerBindingTests(unittest.TestCase):
    """B4: the selected answer's plan scope and its effective revision, before any build."""
    SCENARIO = REPO / "scenarios" / "ambiguous-safer-links"

    def setUp(self):
        self.repo = FakeRepo().__enter__()
        self.addCleanup(self.repo.__exit__)

    def proposal(self, answer, diff, **override):
        record = dict(fixture="ambiguous-safer-links", candidateDiff=diff, answer=answer,
                      requirementSha256=sha((self.SCENARIO / "requirement.md").read_bytes()),
                      revisedRequirementSha256=sha((self.SCENARIO / "replay/answers" / answer
                                                    / "requirements.json").read_bytes()))
        record.update(override)
        return self.repo.proposal(**record)

    def run_policy_only(self, proposal):
        profile = {"scenario": "ambiguous-safer-links", "verifier": "verify-policy-only",
                   "policyOnly": True}
        with mock.patch.object(sandbox, "find_bwrap", return_value=None):
            return self.repo.main(proposal, ["--answer", "policy-only"], root=REPO,
                                  profile=profile)

    def test_declined_expiry_migration_is_rejected_at_admission(self):
        diff = add_file("shortener/src/main/resources/db/migration/V3__link_expiry.sql",
                        "ALTER TABLE links ADD COLUMN expires_at TIMESTAMPTZ;")
        code, receipt, _ = self.run_policy_only(self.proposal("policy-only", diff))
        self.assertEqual((code, receipt["stages"]["admission"]), (1, "failed"))
        self.assertIn("targetPaths", receipt["reason"])
        self.assertEqual(receipt["stages"]["build"], "pending")
        self.assertNotIn("shortener/src/main/resources/db/migration/V3__link_expiry.sql",
                         receipt["answerTargetPaths"])
        self.assertEqual(receipt["answer"], "policy-only")
        self.assertEqual(len(receipt["revisedRequirementSha256"]), 64)

    def test_stale_or_missing_revision_is_rejected_before_build(self):
        diff = add_file("shortener/src/main/java/dev/shortener/app/policy/Z.java", "class Z {}")
        for override in ({"revisedRequirementSha256": "0" * 64},
                         {"revisedRequirementSha256": None}):
            with self.subTest(override=override):
                record = self.proposal("policy-only", diff, **override)
                if override["revisedRequirementSha256"] is None:
                    data = json.loads(record.read_text())
                    del data["revisedRequirementSha256"]
                    record.write_text(json.dumps(data))
                code, receipt, folder = self.run_policy_only(record)
                self.assertEqual((code, receipt["stages"]["admission"]), (1, "failed"))
                self.assertIn("revised requirement digest", receipt["reason"])
                self.assertEqual(receipt["stages"]["build"], "pending")
                shutil.rmtree(folder)

    def test_matching_revision_and_plan_path_pass_admission(self):
        diff = add_file("shortener/src/main/java/dev/shortener/app/policy/Z.java", "class Z {}")
        code, receipt, _ = self.run_policy_only(self.proposal("policy-only", diff))
        self.assertEqual(receipt["stages"]["admission"], "passed")
        self.assertEqual((code, receipt["isolation"]), (2, "unavailable"))


class EntryPointTests(unittest.TestCase):
    def test_every_verifier_rejects_a_bad_proposal_with_a_receipt(self):
        scripts = ["greenfield-shortener-core/contract/verify",
                   "brownfield-click-analytics/contract/verify",
                   "ambiguous-safer-links/contract/verify",
                   "ambiguous-safer-links/contract/verify-policy-only"]
        with tempfile.TemporaryDirectory() as tmp:
            proposal = Path(tmp) / "p.json"
            proposal.write_text(json.dumps({"fixture": "nope", "candidateDiff": "x"}))
            for script in scripts:
                runs = Path(tmp) / script.replace("/", "_")
                path = REPO / "scenarios" / script
                self.assertTrue(os.access(path, os.X_OK), script)
                done = subprocess.run([str(path), str(proposal), "--runs", str(runs),
                                       "--baseline", tmp], cwd=REPO, capture_output=True,
                                      env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                                           "LC_ALL": "C"})
                self.assertEqual(done.returncode, 1, script)
                (folder,) = list(runs.iterdir())
                receipt = json.loads((folder / "receipt.json").read_bytes())
                self.assertEqual(receipt["state"], "rejected")
                trusted = receipt["trustedFilesSha256"]
                self.assertIn("scenarios/" + script, trusted)
                self.assertEqual(trusted["scenarios/" + script],
                                 sha((REPO / "scenarios" / script).read_bytes()))
                for name in ("admission.py", "checks.py", "client.py", "containment.py", "db.py", "harness.py",
                             "importer.py", "launcher.py", "sandbox.py"):
                    self.assertEqual(trusted["scenarios/contract-lib/" + name],
                                     sha((LIB / name).read_bytes()))


if __name__ == "__main__":
    unittest.main()
