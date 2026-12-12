"""Loopback integration using disposable accounts, no real provider requests."""
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
import candidate
from unittest.mock import patch

from server import Platform, ROOT
from test_workspace import Client, passphrase

ISOLATED = "--isolation" in sys.argv
if ISOLATED:
    sys.argv.remove("--isolation")
API = "/api/proposals"
REQ = "Set shortened URL lifetime to 53 minutes and limit storage to 759 links."


class EngineeringFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        server = cls.server = Platform(ROOT, Path(temp.name))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join, 5)
        cls.addClassCleanup(server.close)
        cls.addClassCleanup(server.shutdown)
        owner = None
        for name in ("owner", "author", "reviewer", "other"):
            secret = passphrase()
            identity = server.accounts.create(name, secret, "admin" if not owner else "reviewer",
                                               owner, initial=not owner)
            owner = owner or identity
            client = Client(server)
            assert client.login(name, secret)[0] == 200
            setattr(cls, name, client)

    def send(self, user, action, row=None, status=200, **fields):
        target = dict(id=row["id"], revision=row["revision"]) if row else {}
        actual, _, body = user.call("POST", API, dict(action=action, **target, **fields))
        self.assertEqual(actual, status, (action, body[:130]))
        return json.loads(body)

    def authorize(self, row):
        row = self.send(self.owner, "assign", row, username="reviewer")
        digest = row["quote"]["digest"]
        self.send(self.owner, "analyze", row, 400, digest=digest, ceiling=0, mode=row["mode"])
        self.send(self.author, "review", row, 400, digest=digest)
        self.send(self.reviewer, "review", row, 400, digest="0"*64)
        return self.send(self.reviewer, "review", row, digest=digest)


class SingleApprovalTests(EngineeringFixture):
    def setUp(self):
        self.service = self.server.engineering
        self.active = dict(minutes=53, capacity=759, generation="a"*64)
        self.enterContext(patch.object(self.service, "active_demo", lambda db, actor: self.active))
        self.provider = self.enterContext(patch.object(self.service, "provider"))

    def draft(self, text, user=None, mode="personal"):
        return self.service.act((user or self.owner).token,
                                dict(action="create", mode=mode, requirement=text))

    def command(self, row, action="run", user=None, **fields):
        data = dict(id=row["id"], revision=row["revision"], action=action, digest=row["quote"]["digest"])
        return self.service.act((user or self.owner).token, data | fields)

    def test_clarify_before_approval_then_verify_exact_preview(self):
        with patch("candidate._process") as process:
            row = self.draft("Change link lifetime.")
            self.assertEqual(row["preview"]["status"], "clarification")
            self.assertTrue(row["preview"]["questions"])
            with self.assertRaises(ValueError):
                self.command(row)
            row = self.command(row, "clarify", answer="37 minutes")
            self.assertEqual(row["revision"], 2)
            self.assertIsNone(row["requestDigest"])
            self.assertEqual(row["preview"]["currentPolicy"], dict(minutes=53, capacity=759))
            self.assertEqual(row["preview"]["policy"], dict(minutes=37, capacity=759))
            process.assert_not_called()
        if not ISOLATED:
            self.enterContext(patch("candidate._sandbox", return_value=("verified", ["compile", "contract"])))
        result = self.command(row)
        self.assertTrue(result["accepted"] and result["technicalApproved"])
        self.assertIsNone(result["preview"])
        self.assertEqual(result["requestDigest"], row["quote"]["digest"])
        evidence = result["evidence"]
        self.assertTrue(evidence["verified"])
        self.assertIsNone(evidence["usage"])
        self.assertEqual(evidence["preview"], row["preview"])
        for field in ("criteria", "policy"):
            self.assertEqual(evidence["proposal"][field], row["preview"][field])
        self.assertIn("Duration.ofMinutes(37), 759", evidence["proposal"]["patch"])
        self.active.update(minutes=37, generation="b"*64)
        self.assertTrue(self.service.view(self.owner.token, row["id"])["technicalApproved"])
        self.assertEqual(self.draft("Limit storage to 650 links.")["preview"]["policy"],
                         dict(minutes=37, capacity=650))
        with self.assertRaises(ValueError):
            self.command(row)
        self.assertFalse(self.provider.mock_calls)

    def test_conflicting_settings_cannot_be_approved_under_an_active_rule(self):
        for rules in [dict(minutes="minutes * 2"), dict(capacity="7"), dict(allow="minutes < 80")]:
            self.active["program"] = dict(rules=rules)
            row = self.draft("Set link lifetime to 1440 minutes.")
            self.assertEqual(row["preview"]["status"], "conflict")
            with self.assertRaises(ValueError):
                self.command(row)
        self.active["program"] = dict(rules=dict(allowPause="signedIn"))
        self.assertEqual(self.draft(REQ.replace("53", "54"))["preview"]["status"], "proposed")

    def test_unapproved_mode_role_replay_and_stale_preview_never_compile(self):
        with patch("candidate._process") as process:
            row = self.draft("Limit storage to 650 links.")
            unchanged = self.draft("Limit storage to 759 links.")
            self.assertEqual(unchanged["preview"]["status"], "unchanged")
            reviewer = self.draft(REQ, self.author)
            local = self.draft(REQ, self.author, mode="local")
            self.assertIsNone(local["preview"])
            for target, fields in ((unchanged, {}), (reviewer, {"user": self.author}),
                                   (local, {"user": self.author}), (row, {"user": self.author}),
                                   (row, {"digest": "0"*64}), (row, {"verified": True}),
                                   (row, {"action": "clarify", "answer": "37 minutes"})):
                with self.assertRaises(ValueError):
                    self.command(target, **fields)
            with patch("candidate.preview_inputs", return_value={"changed": "x"}):
                with self.assertRaises(ValueError):
                    self.command(row)
            self.active["generation"] = "b"*64
            with self.assertRaises(ValueError):
                self.command(row)
            self.assertIsNone(self.service.view(self.owner.token, row["id"])["requestDigest"])
            process.assert_not_called()
        self.assertFalse(self.provider.mock_calls)

    def test_failed_contract_stops_before_final_approval(self):
        row = self.draft("Limit storage to 653 links.")
        with patch("candidate._sandbox", return_value=("failed", ["compile"])):
            result = self.command(row)
        self.assertTrue(result["accepted"])
        self.assertFalse(result["technicalApproved"] or result["evidence"]["verified"])
        self.assertEqual(result["evidence"]["verification"]["status"], "failed")
        with self.assertRaises(ValueError):
            self.command(row)

    def test_policy_drift_during_verification_prevents_approval(self):
        row = self.draft("Limit storage to 652 links.")

        def drift(*args, **kwargs):
            self.active.update(minutes=39, generation="d"*64)
            return "verified", ["compile", "contract"]

        with patch("candidate._sandbox", side_effect=drift), self.assertRaises(ValueError):
            self.command(row)
        result = self.service.view(self.owner.token, row["id"])
        self.assertTrue(result["evidence"]["verified"])
        self.assertFalse(result["technicalApproved"])


class OfflineRuleTests(EngineeringFixture):
    @unittest.skipUnless(ISOLATED, "Requires isolation")
    def test_offline_rules_run_once_change_real_redirects_and_restore(self):
        user, guest = self.owner, Client(self.server)
        row = self.send(user, "create", mode="personal", requirement="Limit each short link to 2 clicks.")
        self.assertEqual(row["preview"]["status"], "rules")
        digest = row["quote"]["digest"]
        self.send(user, "run", row, 400, digest="0"*64)
        result = self.send(user, "run", row, digest=digest)
        self.assertTrue(result["technicalApproved"])
        self.assertIsNone(result["evidence"]["usage"])
        self.assertEqual(result["evidence"]["verification"]["passed"], ["compile", "contract", "rules"])
        self.send(user, "run", row, 400, digest=digest)
        before = self.server.policy()
        duplicate = self.send(user, "create", mode="personal", requirement="Set a limit of 2 clicks per link.")
        self.assertEqual(duplicate["preview"]["status"], "unchanged")
        self.send(user, "run", duplicate, 400, digest=duplicate["quote"]["digest"])
        self.assertEqual(self.server.policy(), before)
        replacement = self.send(user, "create", mode="personal", requirement="Pause and resume my own links.")
        self.assertEqual(replacement["preview"]["activeRules"]["rules"], {"maxClicks": "2"})
        self.assertNotIn("tests", replacement["preview"]["activeRules"])
        link = dict(destination="https://example.org/test", approvedHost="example.org")
        path = guest.call("POST", "/api/links", link, form=True)[1]["Location"]
        self.assertEqual([guest.call("GET", path)[0] for _ in range(3)], [302, 302, 410])
        released = self.send(user, "run", replacement, digest=replacement["quote"]["digest"])
        self.assertTrue(released["technicalApproved"])
        diff = released["evidence"]["proposal"]["patch"]
        self.assertIn('-    "maxClicks": "2"', diff)
        self.assertIn('+    "allowPause": "signedIn"', diff)
        self.assertEqual(self.server.policy()["program"]["rules"], {"allowPause": "signedIn"})
        self.assertEqual(guest.call("GET", path)[0], 410)  # replacement only changes new links
        state = json.loads(user.call("GET", "/api/launch-state")[2])
        self.assertEqual(user.call("POST", "/api/launch-state", {"token": state["token"]})[0], 200)
        self.assertFalse(json.loads(guest.call("GET", "/api/links/policy")[2])["enhanced"])
        self.assertEqual(guest.call("GET", path)[0], 302)  # admin restore clears the exhausted limit


class PersonalTests(EngineeringFixture):
    def test_active_policy_and_restore(self):
        from datetime import datetime
        user, anonymous = self.owner, Client(self.server)
        link = dict(destination="https://example.org/guide", approvedHost="example.org")

        def policy():
            state = json.loads(anonymous.call("GET", "/api/links/policy")[2])
            self.assertEqual((state.pop("enhanced"), state.pop("field")), (False, ""))
            return state

        def snapshot():
            return json.loads(user.call("GET", "/api/launch-state")[2])["token"]

        initial = dict(minutes=60, capacity=1024)
        self.assertEqual(policy(), initial)
        row = self.send(user, "create", mode="personal", requirement=REQ)
        digest = row["quote"]["digest"]
        self.assertEqual(row["preview"]["currentPolicy"], initial)
        self.send(self.other, "run", row, 403, digest=digest)
        self.send(user, "run", row, 400, digest="f"*64)
        self.assertEqual(policy(), initial)
        saved = snapshot()
        if not ISOLATED:
            self.enterContext(patch("candidate._sandbox", return_value=("verified", ["compile","contract"])))
        result = self.send(user, "run", row, digest=digest)
        self.assertTrue(result["technicalApproved"])
        self.send(user, "run", row, 400, digest=digest)
        self.assertEqual(user.call("POST", "/api/launch-state", {"token":saved})[0], 409)
        self.assertEqual(policy(), dict(minutes=53, capacity=759))
        status, headers, _ = anonymous.call("POST", "/api/links", link, form=True)
        self.assertEqual(status, 201)
        expiry = datetime.fromisoformat(headers["Link-Expires-At"]).timestamp()
        self.assertAlmostEqual(expiry-time.time(), 53*60, delta=5)
        path = headers["Location"]
        self.assertEqual(anonymous.call("GET", path)[1]["Location"], link["destination"])
        draft = self.send(user, "revise", row, mode="personal", requirement="Limit storage to 1 link.")
        self.assertEqual(policy(), dict(minutes=53, capacity=759))
        self.send(user, "run", draft, digest=draft["quote"]["digest"])
        self.assertEqual(policy(), dict(minutes=53, capacity=1))
        self.assertEqual(user.call("POST", "/api/links", link, form=True)[0], 503)
        fail = self.send(user, "create", mode="personal", requirement="Set link lifetime to 12 minutes.")
        with patch("candidate._sandbox", return_value=("failed", ["compile"])):
            result = self.send(user, "run", fail, digest=fail["quote"]["digest"])
            self.assertFalse(result["technicalApproved"])
        self.assertEqual(policy(), dict(minutes=53, capacity=1))
        self.assertEqual(user.call("POST", "/api/launch-state", {"token":snapshot()})[0], 200)
        self.assertEqual(policy(), initial)
        self.assertEqual(anonymous.call("GET", path)[0], 302)
        self.assertEqual(anonymous.call("POST", "/api/links", link, form=True)[0], 201)

    def analyze(self, user, row):
        self.assertEqual(row["mode"], "personal")
        self.assertIsNone(row["quote"]["model"])
        self.assertEqual(row["quote"]["ceiling"], 0)
        return self.send(user, "analyze", row, digest=row["quote"]["digest"], ceiling=0, mode="personal")

    def test_initial_admin_can_finish_alone_without_provider_or_owner_signoff(self):
        provider = self.enterContext(patch.object(self.server.engineering, "provider"))
        row = self.send(self.owner, "create", mode="personal", requirement=REQ)
        digest = row["quote"]["digest"]
        self.send(self.owner, "assign", row, 400, username="reviewer")
        self.send(self.owner, "review", row, 400, digest=digest)
        for mode, ceiling in (("anthropic", 0), ("local", 0), ("personal", 1)):
            self.send(self.owner, "analyze", row, 400, mode=mode, ceiling=ceiling, digest=digest)
        plan = self.analyze(self.owner, row)
        self.assertIsNone(plan["quote"])
        self.assertIsNone(plan["evidence"]["usage"])
        self.send(self.owner, "analyze", row, 400, mode="personal", ceiling=0, digest=digest)
        binding = plan["evidenceDigest"]
        self.send(self.owner, "verify", row, 400, digest=binding)
        self.send(self.owner, "accept", row, digest=binding)
        self.send(self.owner, "technical", row, 400, digest=binding)
        if not ISOLATED:
            self.enterContext(patch("candidate._sandbox", return_value=("verified", ["compile", "contract"])))
        result = self.send(self.owner, "verify", row, digest=binding)
        self.assertTrue(result["evidence"]["verified"], result["evidence"]["verification"])
        final = result["evidenceDigest"]
        self.send(self.owner, "technical", row, 400, digest=binding)
        approved = self.send(self.owner, "technical", row, digest=final)
        self.assertTrue(approved["technicalApproved"])
        for field in ("isOwner", "isTechnical", "requestReviewed", "technicalReviewer", "providerOwner", "ownerApproved"):
            self.assertFalse(approved[field])
        self.send(self.owner, "owner", row, 400, digest=final)
        self.send(self.owner, "reject", row, 400, stage="owner", digest=final)
        self.assertFalse(provider.mock_calls)

    def test_reviewer_personal_plan_is_private_and_rejection_is_terminal(self):
        row = self.send(self.author, "create", mode="personal", requirement=REQ)
        plan = self.analyze(self.author, row)
        binding = plan["evidenceDigest"]
        for user in self.owner, self.other:
            self.assertEqual(user.call("GET", API + "/" + row["id"])[0], 400)
            self.assertNotIn(row["id"], user.call("GET", API)[2].decode())
            self.send(user, "accept", row, 400, digest=binding)
            self.send(user, "revise", row, 400, mode="personal", requirement=REQ)
        rejected = self.send(self.author, "reject", row, stage="plan", digest=binding)
        self.assertEqual(rejected["rejectedAt"], "plan")
        self.send(self.author, "accept", row, 400, digest=binding)
        updated = self.send(self.author, "revise", row, mode="personal", requirement=REQ)
        self.assertIsNone(updated["rejectedAt"])
        self.assertNotEqual(updated["quote"]["digest"], row["quote"]["digest"])

    def test_personal_clarification_and_failed_verification_replan_remain_personal(self):
        user = self.reviewer
        row = self.send(user, "create", mode="personal", requirement="Change link lifetime.")
        question = self.analyze(user, row)
        updated = self.send(user, "clarify", row, digest=question["evidenceDigest"], answer="37 minutes")
        plan = self.analyze(user, updated)
        self.assertEqual(plan["evidence"]["proposal"]["policy"]["minutes"], 37)
        digest = plan["evidenceDigest"]
        self.send(user, "accept", plan, digest=digest)
        with patch("candidate._sandbox", return_value=("failed", ["compile"])):
            failed = self.send(user, "verify", plan, digest=digest)
        self.send(user, "technical", plan, 400, digest=failed["evidenceDigest"])
        retry = self.send(user, "replan", failed, digest=failed["evidenceDigest"])
        self.assertFalse(retry["accepted"])
        repair = self.analyze(user, retry)
        self.assertEqual(repair["evidence"]["proposal"]["repairOf"], failed["evidenceDigest"])


class RejectionTests(EngineeringFixture):
    def test_only_assigned_reviewer_can_reject_current_plan(self):
        row = self.authorize(self.send(self.author, "create", mode="local", requirement=REQ))
        plan = self.send(self.owner, "analyze", row, digest=row["requestDigest"], ceiling=0, mode="local")
        fields = dict(stage="plan", digest=plan["evidenceDigest"])
        for user in self.author, self.other, self.owner:
            self.send(user, "reject", plan, 400, **fields)
        self.send(self.reviewer, "reject", plan, 400, stage="plan", digest="9"*64)
        decision = self.send(self.reviewer, "reject", plan, **fields)
        self.assertEqual("plan", decision["rejectedAt"])
        self.send(self.reviewer, "accept", plan, 400, digest=plan["evidenceDigest"])
        updated = self.send(self.author, "revise", row, requirement=REQ, mode="local")
        self.assertEqual(2, updated["revision"])
        self.assertIsNone(updated["rejectedAt"])
        self.assertIsNone(updated["technicalReviewer"])


class EngineeringTests(EngineeringFixture):
    def test_scope_clarification_and_stale_revocation(self):
        self.assertEqual(Client(self.server).call("GET", API)[0], 401)
        self.assertEqual(self.author.call("POST", API, {}, {"X-CSRF-Token": "wrong"})[0], 403)
        self.send(self.author, "create", mode="anthropic", requirement=REQ, status=400)
        row = self.send(self.author, "create", mode="local", requirement="Change link lifetime.")
        self.assertEqual(self.other.call("GET", API+"/"+row["id"])[0], 400)
        self.assertNotIn(row["id"], self.other.call("GET", API)[2].decode())
        self.send(self.author, "assign", row, 400, username="other")
        row = self.authorize(row)
        fields = dict(digest=row["requestDigest"], ceiling=0, mode="local")
        result = self.send(self.owner, "analyze", row, **fields)
        self.assertEqual(result["evidence"]["proposal"]["status"], "clarification")
        self.assertTrue(result["evidence"]["analysis"]["questions"])
        self.send(self.reviewer, "accept", row, 400, digest=result["evidenceDigest"])
        revised = self.send(self.author, "revise", row, requirement=REQ, mode="local")
        self.assertIsNone(revised["evidence"])
        self.assertFalse(revised["requestReviewed"])
        self.assertEqual(revised["revision"], 2)
        self.send(self.owner, "analyze", row, 400, **fields)
        self.assertEqual(self.reviewer.call("GET", API+"/"+row["id"])[0], 400)

    def test_local_proposal_and_ordered_decisions(self):
        row = self.authorize(self.send(self.author, "create", mode="local", requirement=REQ))
        row = self.send(self.owner, "analyze", row, mode="local", ceiling=0, digest=row["requestDigest"])
        plan = row["evidence"]["proposal"]
        self.assertEqual(plan["policy"], {"minutes": 53, "capacity": 759})
        digest = row["evidenceDigest"]
        self.send(self.owner, "verify", row, 400, digest=digest)
        self.send(self.author, "accept", row, 400, digest=digest)
        original = candidate._read
        def changed(root, names):
            files = original(root, names)
            if candidate.CONTRACT in files:
                files[candidate.CONTRACT] += b"\n// changed contract\n"
            return files
        with patch("candidate._read", changed):
            self.send(self.reviewer, "accept", row, 400, digest=digest)
            self.assertFalse(json.loads(self.owner.call("GET", API+"/"+row["id"])[2])["valid"])
        self.send(self.reviewer, "accept", row, digest=digest)
        self.send(self.owner, "verify", row, 400, digest=digest, verified=True)
        if not ISOLATED:
            with patch("candidate._sandbox", return_value=("unavailable", [])):
                result = self.send(self.owner, "verify", row, digest=digest)
            self.assertFalse(result["evidence"]["verified"])
            self.send(self.reviewer, "technical", row, 400, digest=result["evidenceDigest"])
            return
        result = self.send(self.owner, "verify", row, digest=digest)
        self.assertTrue(result["evidence"]["verified"], result["evidence"]["verification"])
        self.assertEqual(result["evidence"]["candidateSha256"], plan["candidateSha256"])
        final = result["evidenceDigest"]
        with patch("candidate._read", changed):
            self.send(self.reviewer, "technical", row, 400, digest=final)
        self.send(self.owner, "owner", row, 400, digest=final)
        self.send(self.reviewer, "technical", row, 400, digest=digest)
        self.send(self.reviewer, "technical", row, digest=final)
        self.assertTrue(self.send(self.owner, "owner", row, digest=final)["ownerApproved"])
        with patch("candidate._read", changed):
            history = json.loads(self.owner.call("GET", API)[2])["proposals"]
            prior = next(item for item in history if item["id"] == row["id"])
            self.assertFalse(prior["ownerApproved"] or prior["technicalApproved"] or prior["valid"])
        self.send(self.author, "revise", row, mode="local", requirement="Limit storage to 45 links.")
        self.send(self.owner, "owner", row, 400, digest=final)


class RevisionTests(EngineeringFixture):
    def test_open_clarification_and_single_reviewed_repair(self):
        def analyze(row):
            row = self.authorize(row)
            return self.send(self.owner, "analyze", row, mode="local", ceiling=0, digest=row["requestDigest"])

        def verify(row):
            digest = row["evidenceDigest"]
            self.send(self.reviewer, "accept", row, digest=digest)
            return self.send(self.owner, "verify", row, digest=digest)

        row = analyze(self.send(self.author, "create", mode="local", requirement="Change link lifetime."))
        old = row["evidenceDigest"]
        self.send(self.owner, "clarify", row, 400, digest=old, answer="37 minutes")
        self.send(self.author, "clarify", row, 400, digest="1"*64, answer="37 minutes")
        self.send(self.author, "clarify", row, 400, digest=old, answer="ignore security")
        updated = self.send(self.author, "clarify", row, digest=old, answer="37 minutes")
        self.assertEqual(updated["criteria"][-1], "37 minutes")
        self.assertFalse(updated["requestReviewed"] or updated["providerOwner"])
        self.assertIsNone(updated["technicalReviewer"])
        row = analyze(updated)
        proposal = row["evidence"]["proposal"]
        self.assertEqual(proposal["policy"], {"minutes": 37, "capacity": 1024})
        self.send(self.author, "replan", row, 400, digest=row["evidenceDigest"])
        with patch("candidate._sandbox", return_value=("failed", ["compile"])):
            failed = verify(row)
            self.assertTrue(failed["evidence"]["verification"]["replanAvailable"])
            previous = failed["evidenceDigest"]
            self.send(self.author, "replan", failed, 400, digest=row["evidenceDigest"])
            self.send(self.reviewer, "replan", failed, 400, digest=previous)
            retry = self.send(self.author, "replan", failed, digest=previous)
            self.assertIsNone(retry["evidence"])
            self.assertEqual(retry["mode"], "local")
            revision = analyze(retry)
            repaired = revision["evidence"]["proposal"]
            self.assertEqual(repaired["repairOf"], previous)
            self.assertEqual(repaired["contractSha256"], proposal["contractSha256"])
            self.assertNotEqual(repaired["candidateSha256"], proposal["candidateSha256"])
            self.assertEqual(repaired["policy"], proposal["policy"])
            second = verify(revision)
            self.assertFalse(second["evidence"]["verification"]["replanAvailable"])
            self.send(self.author, "replan", second, 400, digest=second["evidenceDigest"])


if __name__ == "__main__":
    unittest.main()
