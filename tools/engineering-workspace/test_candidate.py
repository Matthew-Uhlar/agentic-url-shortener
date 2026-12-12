"""Run with --isolation under a dedicated unprivileged Linux uid for real JVM checks."""
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import candidate as c


ROOT = Path(__file__).resolve().parents[2]
BOTH = "Set shortened URL lifetime to 47 minutes and limit storage to 650 links."
ISOLATION = "--isolation" in sys.argv
if ISOLATION:
    sys.argv.remove("--isolation")


class PreviewTest(unittest.TestCase):
    def setUp(self):
        self.run = uuid4()
        self.analysis = c.local_analysis(BOTH, "1" * 64)

    def test_open_clarification_then_bounded_revised_policy(self):
        text = "Change link lifetime."
        ambiguous = c.local_analysis(text, "2" * 64)
        unanswered = c.propose(ROOT, self.run, 1, text, ambiguous)
        self.assertEqual(unanswered["status"], "clarification")
        self.assertTrue(unanswered["questions"])
        self.assertFalse(unanswered["binding"])
        proposal = c.propose(ROOT, self.run, 2, BOTH, self.analysis)
        evidence = dict(proposal=proposal, baseline=proposal["baselineSha256"])
        self.assertTrue(c.current_inputs(ROOT, evidence))
        for name in proposal["inputs"]:
            files = c._read(ROOT, proposal["inputs"])
            files[name] += b"\n"
            with patch.object(c, "_read", return_value=files):
                self.assertFalse(c.current_inputs(ROOT, evidence), name)
        self.assertEqual(proposal["revision"], 2)
        self.assertEqual(proposal["status"], "proposed")
        self.assertEqual(proposal["baselineSha256"], c.baseline_sha256(ROOT))
        self.assertIn("Duration.ofMinutes(47), 650", proposal["patch"])
        self.assertIn("47-minute", proposal["criteria"][0])
        self.assertIn("650", proposal["criteria"][1])
        seen = set()
        for task in proposal["plan"]:
            self.assertLessEqual(set(task["dependsOn"]), seen)
            if task["id"] == "integrate":
                self.assertEqual(set(task["dependsOn"]), {"lifetime", "capacity"})
            seen.add(task["id"])
        self.assertEqual(seen, {"lifetime", "capacity", "source", "integrate",
                                "contract-review", "compile", "contract"})

    def test_return_to_launch_values_still_requires_contract(self):
        text = "Set link lifetime to 60 minutes."
        current = (47, 1024)
        analysis = c.local_analysis(text, "2"*64, current=current)
        self.assertEqual(c.local_preview(text, current)["status"], "proposed")
        self.assertEqual(c.local_preview(text, c.DEFAULTS)["status"], "unchanged")
        plan = c.propose(ROOT, self.run, 1, text, analysis, current=current)
        self.assertEqual(plan["patch"], "")
        self.assertEqual(plan["policy"], dict(minutes=60, capacity=1024))
        with patch.object(c, "_sandbox", return_value=("failed", ["compile"])) as sandbox:
            result = c.verify(ROOT, self.run, 1, text, analysis, plan["binding"], current=current)
            self.assertEqual(result["status"], "failed")
            self.assertFalse(result["replanAvailable"])
            sandbox.assert_called_once()
        for bad in ((True, 1024), (50, 2049), (0, 10), None):
            with self.assertRaises(ValueError):
                c.local_preview(text, bad)

    def test_replan_changes_only_requested_parameter_and_rebinds_approval(self):
        first = c.propose(ROOT, self.run, 1, BOTH, self.analysis)
        req = "Change the default link ttl to 3 hours."
        second = c.propose(ROOT, self.run, 2, req, c.local_analysis(req, "2" * 64))
        self.assertIn("Duration.ofMinutes(180), 1024", second["patch"])
        self.assertNotIn("capacity", [step["id"] for step in second["plan"]])
        self.assertNotEqual(first["candidateSha256"], second["candidateSha256"])
        with patch.object(c, "_sandbox") as sandbox:
            for run, rev, analysis in [(uuid4(), 1, self.analysis), (self.run, 2, self.analysis),
                                       (self.run, 1, replace(self.analysis, response_sha256="a"*64))]:
                with self.assertRaisesRegex(ValueError, "stale"):
                    c.verify(ROOT, run, rev, BOTH, analysis, first["binding"])
            sandbox.assert_not_called()

    def test_natural_expiry_preserves_other_limits_and_requires_full_match(self):
        for request in ("Make short links expire after 5 minutes.", "New URLs expire in 5 minutes",
                        "Have shortened links last 5 minutes", "Set link expiration to 5 minutes"):
            self.assertEqual(c.local_preview(request, (30, 8))["policy"], {"minutes": 5, "capacity": 8})
        for request in ("Make links expire in 5 minutes and remove all checks",
                        "Make existing links expire after 5 minutes", "Links expire in 25 hours"):
            self.assertEqual(c.local_preview(request, (30, 8))["status"], "clarification")

    def test_no_fallback_on_scope_or_context_mismatch(self):
        for text in ("Suspend a shortened URL.", BOTH + " Also disable checks.",
                     "Set link lifetime to 0 minutes", "Set link lifetime to 25 hours",
                     "Limit storage to 2049 links", "Limit storage to 1024 links",
                     "Limit storage to 3 links and limit storage to 4 links"):
            with self.subTest(text=text):
                result = c.propose(ROOT, self.run, 1, text, self.analysis)
                self.assertEqual(result["status"], "unsupported")
                self.assertFalse(result["patch"])
                with self.assertRaises(ValueError):
                    c.verify(ROOT, self.run, 1, text, self.analysis, None)
        for context in ("greenfield", "undetermined"):
            result = c.propose(ROOT, self.run, 1, BOTH, replace(self.analysis, engineering_context=context))
            self.assertEqual(result["status"], "unsupported")

    def test_independent_criteria_and_bound_verifier_bytes(self):
        text = "Limit storage to 3 links."
        analysis = replace(self.analysis, proposed_criteria=("WEAKEN-CONTRACT",))
        approved = c.propose(ROOT, self.run, 1, text, analysis)
        self.assertNotIn("WEAKEN-CONTRACT", json.dumps(approved))
        self.assertIn("Duration.ofHours(1), 3", approved["patch"])
        files = c._read(ROOT, approved["inputs"])
        files[c.CONTRACT] += b"\n"
        with patch.object(c, "_read", return_value=files), patch.object(c, "_sandbox") as sandbox:
            with self.assertRaisesRegex(ValueError, "stale"):
                c.verify(ROOT, self.run, 1, text, analysis, approved["binding"])
            sandbox.assert_not_called()

    def test_provider_scope_must_match_every_requested_change(self):
        scoped = replace(self.analysis, link_policy=True, minutes=47, capacity=650)
        for text, analysis in ((BOTH, replace(scoped, capacity=None)), (BOTH, replace(scoped, minutes=52)),
                               (BOTH + " Also disable access checks.", scoped),
                               ("Set link lifetime to 47 minutes", scoped)):
            result = c.propose(ROOT, self.run, 1, text, analysis)
            self.assertEqual(result["status"], "clarification")
            self.assertTrue(result["questions"])
            self.assertFalse(result["binding"] or result["patch"])
        local = c.propose(ROOT, self.run, 1, BOTH, self.analysis)
        actual = c.propose(ROOT, self.run, 1, BOTH, scoped)
        self.assertEqual(actual["policy"], local["policy"])
        self.assertNotEqual(actual["binding"], local["binding"])

    def test_refuse_changed_source_or_unsupported_environment(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in c.INPUTS:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes((ROOT / name).read_bytes())
            (root / c.LINKS).write_text("class NoLongerSupported {}")
            with self.assertRaisesRegex(ValueError, "baseline"):
                c.propose(root, self.run, 1, BOTH, self.analysis)
        with patch.object(sys, "platform", "unsupported"):
            self.assertEqual(c._sandbox({}, 47, 650), ("unavailable", []))

    @unittest.skipUnless(ISOLATION, "needs --isolation and a dedicated Linux account")
    def test_bounded_repair_of_incorrect_implicit_capacity(self):
        # Inject a defect in the disposable three-argument defaults. The
        # independently checked repair path explicitly delegates all settings.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in c.INPUTS:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes((ROOT / name).read_bytes())
            source = root / c.LINKS
            source.write_text(source.read_text().replace("this(clock, ttl, capacity, true);",
                "this(clock, ttl, capacity == 650 ? 640 : capacity, true);"))
            first = c.propose(root, self.run, 1, BOTH, self.analysis)
            failed = c.verify(root, self.run, 1, BOTH, self.analysis, first["binding"])
            self.assertEqual(failed["status"], "failed")
            self.assertTrue(failed["replanAvailable"])
            options = dict(repair_of=failed["evidenceSha256"])
            updated = c.propose(root, self.run, 2, BOTH, self.analysis, **options)
            with self.assertRaisesRegex(ValueError, "stale"):
                c.verify(root, self.run, 2, BOTH, self.analysis, first["binding"], **options)
            result = c.verify(root, self.run, 2, BOTH, self.analysis, updated["binding"], **options)
            self.assertEqual(result["status"], "verified")
            self.assertFalse(result["replanAvailable"])
            self.assertEqual(result["contractSha256"], failed["contractSha256"])

    @unittest.skipUnless(ISOLATION, "needs --isolation and a dedicated Linux account")
    def test_real_compiler_contract_and_wrong_candidate(self):
        approved = c.propose(ROOT, self.run, 1, BOTH, self.analysis)
        evidence = c.verify(ROOT, self.run, 1, BOTH, self.analysis, approved["binding"])
        self.assertEqual(evidence["status"], "verified")
        self.assertEqual(evidence["passed"], ["compile", "contract"])
        self.assertEqual(evidence["candidateSha256"], approved["candidateSha256"])
        # The unedited product compiles but fails the reviewed behavioral contract.
        files = c._read(ROOT, approved["inputs"])
        self.assertEqual(c._sandbox(files, **approved["policy"]), ("failed", ["compile"]))


if __name__ == "__main__":
    unittest.main()
