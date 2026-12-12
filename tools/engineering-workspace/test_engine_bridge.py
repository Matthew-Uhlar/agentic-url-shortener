"""Exercise the replay decision bridge without a database or external service."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
import uuid

from engine_bridge import Refused, Workspace, binding_args


TECHNICAL = "AWAITING_TECHNICAL_REVIEW"
OWNER = "AWAITING_OWNER_APPROVAL"


class ReplayDecisionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ws = Workspace(Path(__file__).resolve().parents[2], Path(temp.name))
        self.ws.enabled = True
        self.key, self.run = str(uuid.uuid4()), str(uuid.uuid4())
        (self.ws.home / self.key).mkdir()
        self.ws.save({"id": self.key, "run": self.run, "journal": [],
                      "intake": {"mode": "replay", "admitted": True}})
        self.binding = {"planRevision": 3, "requirementSha256": "1" * 64, "patchSha256": "2" * 64,
                        "candidateSha256": "3" * 64, "evidenceSha256": "4" * 64,
                        "baseCommit": "5" * 40, "candidateCommit": "6" * 40}
        self.ws.cli = Mock()

    def trace(self, state, **extra):
        return {"run": self.run, "demoMode": True, "state": state, "binding": self.binding, **extra}

    def decide(self, decision="approve", **extra):
        return self.ws.action(self.key, "decide", {"decision": decision, "binding": self.binding, **extra})

    def test_resume_records_an_owner_reason(self):
        self.ws.launch = Mock()
        self.ws.action(self.key, "resume", {})
        self.ws.launch.assert_called_once_with(self.key, ["resume", "--run", self.run, "--as", "owner",
                                                        "--reason", "workspace demo resume after safe stop"],
                                              "demo resume")

    def test_approve_records_two_simulated_gates_and_stops_before_promotion(self):
        self.ws.cli.side_effect = [self.trace(TECHNICAL), {"accepted": True, "state": OWNER},
                                   self.trace(OWNER), {"accepted": True, "state": "APPROVED"}]
        self.assertEqual(self.decide(), {"accepted": True, "state": "APPROVED", "journalRecorded": True})
        trace = ["trace", "--run", self.run]
        flags = ["--decision", "approve", *binding_args(self.binding)]
        self.assertEqual([c.args[1] for c in self.ws.cli.call_args_list], [
            trace, ["approve", "--run", self.run, "--role", "technical", "--as", "codex", *flags],
            trace, ["approve", "--run", self.run, "--role", "owner", "--as", "owner", *flags]])
        journal = self.ws.load(self.key)["journal"]
        self.assertEqual(len(journal), 2)
        self.assertEqual(journal[0]["detail"]["review"], journal[1]["detail"]["review"])
        for entry in journal:
            self.assertIs(entry["detail"]["simulated"], True)
            self.assertEqual(entry["detail"]["binding"], self.binding)
            self.assertEqual(entry["outcome"], "accepted")

    def test_reject_only_at_the_pending_gate(self):
        for gate, role in ((TECHNICAL, "technical"), (OWNER, "owner")):
            self.ws.cli.reset_mock()
            self.ws.cli.side_effect = [self.trace(gate), {"accepted": True, "state": "REJECTED"}]
            self.assertEqual(self.decide("reject")["state"], "REJECTED")
            self.assertEqual(self.ws.cli.call_count, 2)
            self.assertIn(role, self.ws.cli.call_args.args[1])
            self.assertIn("reject", self.ws.cli.call_args.args[1])

    def test_unconfirmed_then_explicit_retry_only_at_remaining_gate(self):
        self.ws.cli.side_effect = [self.trace(TECHNICAL), Refused("interrupted"),
                                   self.trace(OWNER), {"accepted": True, "state": "APPROVED"}]
        self.assertIsNone(self.decide()["accepted"])
        self.assertEqual(self.ws.cli.call_count, 2)
        self.assertEqual(self.decide()["state"], "APPROVED")
        self.assertEqual(self.ws.cli.call_count, 4)
        self.assertIn("owner", self.ws.cli.call_args.args[1])

    def test_binding_change_between_gates_stops_the_second_write(self):
        self.ws.cli.side_effect = [self.trace(TECHNICAL), {"accepted": True, "state": OWNER},
                                   self.trace(OWNER, binding=self.binding | {"evidenceSha256": "f" * 64})]
        self.assertIs(self.decide()["accepted"], False)
        self.assertEqual(self.ws.cli.call_count, 3)

    def test_stale_or_stopped_trace_cannot_dispatch(self):
        for trace in (self.trace("APPROVED"), self.trace(TECHNICAL, stopRequested=True),
                      self.trace(OWNER, binding=self.binding | {"planRevision": 4}),
                      self.trace(TECHNICAL, binding=self.binding | {"baseCommit": "7" * 40})):
            self.ws.cli.reset_mock()
            self.ws.cli.return_value = trace
            self.assertIs(self.decide()["accepted"], False)
            self.assertEqual(self.ws.cli.call_count, 1)
        self.assertEqual(self.ws.load(self.key)["journal"], [])

    def test_invalid_input_and_non_demo_trace_refused(self):
        for values in ({"decision": "yes"}, {"role": "owner"}, {"binding": {}}):
            with self.assertRaises(Refused):
                self.decide(**values)
        self.ws.cli.assert_not_called()
        self.ws.cli.return_value = self.trace(TECHNICAL, demoMode=False)
        with self.assertRaises(Refused):
            self.decide()
        self.assertEqual(self.ws.cli.call_count, 1)

    def test_refused_technical_review_never_continues(self):
        self.ws.cli.side_effect = [self.trace(TECHNICAL), {"accepted": False, "state": OWNER}]
        self.assertIs(self.decide()["accepted"], False)
        self.assertEqual(self.ws.cli.call_count, 2)
        self.assertEqual(self.ws.load(self.key)["journal"][0]["outcome"], "refused")

    def test_admitted_replay_is_required_before_trace(self):
        record = self.ws.load(self.key)
        for intake in ({"mode": "live", "admitted": True}, {"mode": "replay", "admitted": False}):
            self.ws.save(record | {"intake": intake})
            with self.assertRaises(Refused):
                self.decide()
        self.ws.cli.assert_not_called()

    def test_first_incomplete_journal_is_visible_after_second_gate(self):
        self.ws.cli.side_effect = [self.trace(TECHNICAL), {"accepted": True, "state": OWNER},
                                   self.trace(OWNER), {"accepted": True, "state": "APPROVED"}]
        self.ws.complete_control = Mock(side_effect=[False, True])
        self.assertEqual(self.decide(), {"accepted": True, "state": "APPROVED", "journalRecorded": False})


if __name__ == "__main__":
    unittest.main()
