from dataclasses import replace
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

from proposal_gate import Approval, Request, simulate
from testing_budget import Blocked, TestingBudget


class ProposalGateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.b = TestingBudget(Path(tmp.name) / "budget")
        self.b.initialize(0, 1000)
        self.b.enable(True)
        self.q = Request(uuid4(), uuid4(), 1, "claude-haiku-5-5",
                         "Let owners pause a link", ("Paused links return 410",), "a"*64, 100)
        self.b.grant(self.q.actor, self.q.run, 500, 1, int(time.time()) + 300)
        self.a = Approval(self.q.digest(), 100, 1000001, 2000000, 5)
        self.provider = Mock(return_value=b"untrusted")
        self.count = Mock(return_value=50)

    def send(self, **changes):
        return simulate(self.b, uuid4(), replace(self.q, **changes),
                        self.a, self.count, self.provider)

    def test_new_request_and_hold(self):
        self.assertEqual(self.send(), b"untrusted")
        body = json.loads(self.provider.call_args.args[0])
        data = json.loads(body["messages"][0]["content"])
        self.assertEqual(data["requirement"], self.q.requirement)
        self.assertEqual(data["criteria"], list(self.q.criteria))
        self.assertEqual(self.b.report()["held"], 306)
        with self.assertRaises(Blocked):
            self.send()
        self.provider.assert_called_once()

    def test_binding(self):
        for change in [dict(actor=uuid4()), dict(run=uuid4()), dict(revision=2),
                       dict(requirement="Different"), dict(criteria=()),
                       dict(baseline_sha256="b"*64), dict(max_tokens=99),
                       dict(model="claude-sonnet-5-5")]:
            with self.assertRaises(Blocked):
                self.send(**change)
        self.count.assert_not_called()
        self.provider.assert_not_called()

    def test_feature_is_explicit_and_binds_approval(self):
        feature = replace(self.q, feature=True)
        data = json.loads(feature.body())
        self.assertIn("schema (integer 3)", data["system"])
        self.assertIn("allowPause", data["system"])
        self.assertNotIn("Make reasonable assumptions", data["system"])
        self.assertIn("up to four targeted questions", data["system"])
        self.assertIn("Ask the requester directly", data["system"])
        self.assertIn("one focused question", json.loads(feature.body(historical=True))["system"])
        self.assertIn("unsupported, program null", data["system"])
        self.assertNotIn("ask at least one", data["system"])
        self.assertNotIn("assumptions", json.loads(self.q.body())["system"])
        self.assertEqual(len({q.digest() for q in (self.q, feature, replace(self.q, link_policy=True))}), 3)
        for change in (dict(feature=True), dict(feature=1), dict(feature=True, link_policy=True),
                       dict(feature=True, requirement="界"*2000)):
            with self.assertRaises(Blocked):
                self.send(**change)
        self.count.assert_not_called()
        self.provider.assert_not_called()

    def test_bounds(self):
        for change in [dict(max_tokens=2049), dict(model="unsupported"),
                       dict(requirement="界"*3000), dict(criteria=(" ",))]:
            with self.assertRaises(Blocked):
                replace(self.q, **change).body()
        for value in [True, 0, 101]:
            self.count.return_value = value
            with self.assertRaises(Blocked):
                self.send()
        self.count.return_value = 1
        self.a = replace(self.a, overhead=500)
        with self.assertRaises(Blocked):
            self.send()
        self.provider.assert_not_called()

    def test_timeout(self):
        self.provider.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.send()
        self.assertEqual(self.b.report()["held"], 306)

    def test_shutdown(self):
        reserve = self.b.reserve

        def shutdown(*args, **kwargs):
            reserve(*args, **kwargs)
            self.b.enable(False)

        self.b.reserve = shutdown
        with self.assertRaises(Blocked):
            self.send()
        self.provider.assert_not_called()


if __name__ == "__main__":
    unittest.main()
