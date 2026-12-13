"""Operator checks. No model calls, process launches or external review credentials."""
import copy
import tempfile
import importlib.util
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import source_agent as agent
import source_exchange as exchange
import source_flow as flow
import source_review as review
import source_worker as worker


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


class CandidateIntake(unittest.TestCase):
    """Exercise the real exchange reader and stop before creating a workspace."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.exchange = Path(folder.name).resolve()
        self.path = self.exchange / "candidate.json"
        self.keys = self.exchange / "reviewers.json"
        self.write(self.keys, flow.encoded({"technical": "01" * 32, "owner": "02" * 32}))
        record = json.loads((agent.ROOT / "docs/evidence/publication/source-proof.json").read_bytes())
        response = json.loads((agent.ROOT / "scenarios/labeled-links/example/response.json").read_bytes())
        self.bundle = {"state": "ready-for-verification", "brief": record["brief"],
                       "briefSha256": flow.sha(flow.encoded(record["brief"])),
                       "calls": record["calls"], "response": response}
        self.write(self.path, flow.encoded(self.bundle))

    @staticmethod
    def write(path, data):
        path.write_bytes(data)
        path.chmod(0o600)

    def test_worker_uses_only_the_checked_snapshot(self):
        original = exchange.read_bytes
        reads = []

        def read_once(path, limit):
            data = original(path, limit)
            if path == self.path:
                reads.append(limit)
                # The handoff may no longer exist once its checked bytes are returned.
                path.rename(path.with_suffix(".consumed"))
            return data

        class ReadyForWorkspace(Exception):
            pass

        with patch.object(exchange, "read_bytes", side_effect=read_once), \
             patch.object(worker, "Workspace", side_effect=ReadyForWorkspace):
            with self.assertRaises(ReadyForWorkspace):
                worker.run(self.exchange, self.exchange / "unused")
        self.assertEqual(reads, [400000])

    @unittest.skipUnless(os.name == "posix", "POSIX file permissions")
    def test_rejects_nonprivate_candidate(self):
        self.path.chmod(0o644)
        with self.assertRaises(flow.SourceError):
            agent.read_candidate(self.path)

    @unittest.skipUnless(os.name == "posix", "POSIX links")
    def test_rejects_multiple_names_for_candidate(self):
        os.link(self.path, self.exchange / "additional-name")
        with self.assertRaises(flow.SourceError):
            agent.read_candidate(self.path)

    def test_rejects_duplicate_fields_and_oversized_input(self):
        for raw in (b'{"state":"first","state":"second"}', b" " * 400001):
            with self.subTest(length=len(raw)), self.assertRaises(flow.SourceError):
                self.write(self.path, raw)
                agent.read_candidate(self.path)

    def test_rejects_changed_confirmed_brief_or_response(self):
        for key in ("brief", "response"):
            changed = copy.deepcopy(self.bundle)
            changed[key]["summary"] = "Different request"
            self.write(self.path, flow.encoded(changed))
            with self.subTest(key=key), self.assertRaises(flow.SourceError):
                agent.read_candidate(self.path)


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
