"""Operator checks. No model calls, process launches or external review credentials."""
import copy
import tempfile
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import source_agent as agent
import source_flow as flow
import source_review as review


class OperatorIntake(unittest.TestCase):
    def setUp(self):
        self.data = {"state": "new", "brief": {"mode": "operator", "password": False, "decisions": [],
            "request": "Add labels.", "model": "test", "baseDigest": flow.sha(flow.encoded(flow.context(agent.ROOT)))},
            "calls": []}

    @patch.object(agent, "ask")
    def test_clarify_again_and_block_generation_until_confirmed(self, ask):
        ask.side_effect = [
            {"questions": ["Who can see a label?"], "summary": "Add labels.", "criteria": []},
            {"questions": ["Can the creator edit it?"], "summary": "Public labels.", "criteria": []},
            {"questions": [], "summary": "Public labels at creation.", "criteria": ["Show label on GET."]}]
        data = self.data
        agent.run(data, "interpret", None)
        for answer in ("Anyone with the link.", "Only at creation."):
            self.assertEqual(data["state"], "clarifying")
            with self.assertRaises(flow.SourceError):
                agent.run(data, "confirm", flow.sha(flow.encoded(data["brief"])))
            agent.run(data, "answer", [answer])
        self.assertEqual(data["state"], "awaiting-confirmation")
        prior = flow.sha(flow.encoded(data["brief"]))
        agent.run(data, "select-contract", "labeled-links")
        self.assertEqual(flow.profile(data["brief"]), "labeled-links")
        with self.assertRaises(flow.SourceError):
            agent.run(data, "confirm", prior)
        self.assertEqual([call.args[0] for call in ask.call_args_list], [flow.INTERPRET] * 3)
        self.assertNotIn("response", data)

    @patch.object(agent, "ask")
    @patch("builtins.print")
    def test_guided_terminal_resumes_without_implicit_confirmation(self, _, ask):
        ask.side_effect = [
            {"questions": ["Who sees labels?"], "summary": "Label a link.", "criteria": []},
            {"questions": [], "summary": "Public labels.", "criteria": ["Return the label on GET."]}]
        with tempfile.TemporaryDirectory() as d:
            journal = Path(d) / "example.json"
            with patch("builtins.input", side_effect=["Label a link.", ""]):
                agent.guided(journal)
            self.assertEqual(json.loads(journal.read_bytes())["state"], "clarifying")
            with patch("builtins.input", side_effect=["Anyone.", "labeled-links", ""]):
                agent.guided(journal)
            saved = json.loads(journal.read_bytes())
            self.assertEqual(saved["state"], "awaiting-confirmation")
            self.assertEqual(flow.profile(saved["brief"]), "labeled-links")
            self.assertNotIn("response", saved)
            self.assertEqual(ask.call_count, 2)

    @patch.object(agent, "ask", side_effect=flow.SourceError("unavailable"))
    def test_model_failure_has_no_replay_fallback(self, ask):
        with self.assertRaises(flow.SourceError):
            agent.run(self.data, "interpret", None)
        self.assertEqual(ask.call_count, 1)
        self.assertNotIn("response", self.data)


class PublishedProof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = agent.ROOT / "docs/evidence/publication"
        cls.record = json.loads((base / "source-proof.json").read_bytes())
        cls.patch = (base / "source-proof.patch").read_bytes()

    def test_answers_plan_and_scope_are_bound(self):
        review.verify_inputs(self.record)
        for path in (("answers", 0, 1), ("plan", "impact", 0), ("criteria", 0), ("brief", "summary")):
            changed = copy.deepcopy(self.record)
            obj = changed
            for key in path[:-1]:
                obj = obj[key]
            obj[path[-1]] += " altered"
            with self.subTest(path=path), self.assertRaises(ValueError):
                review.verify_inputs(changed)

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "optional Ed25519 verification dependency")
    def test_signatures_bind_role_patch_and_run(self):
        from cryptography.exceptions import InvalidSignature
        review.verify(self.record, self.patch)
        with self.assertRaises(ValueError):
            review.verify(self.record, self.patch + b"\n")
        changed = copy.deepcopy(self.record)
        roles = changed["trace"]["approvals"]
        if len(roles) == 2:
            roles[1]["provenance"] = roles[0]["provenance"]
        else:
            changed["reviewKeys"]["technical"], changed["reviewKeys"]["owner"] = (
                changed["reviewKeys"]["owner"], changed["reviewKeys"]["technical"])
        with self.assertRaises(InvalidSignature):
            review.verify(changed, self.patch)
        changed = copy.deepcopy(self.record)
        changed["trace"]["run"] = "00000000-0000-0000-0000-000000000000"
        with self.assertRaises(InvalidSignature):
            review.verify(changed, self.patch)


if __name__ == "__main__":
    unittest.main()
