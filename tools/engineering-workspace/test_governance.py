"""Synthetic accounts only. No HTTP provider, paid call or release."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch

from accounts import Accounts, Denied, IDLE
from governance import Governance


REQUEST = "Make it possible to suspend and restore a shortened URL."
HASH = "1" * 64
PLAN = {"verified": False, "criteria": ["Suspended URLs must not redirect."]}
RESULT = {**PLAN, "verified": True, "candidateSha256": "2" * 64, "testsPassed": 3}


class GovernanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.clock = [1000]
        cls.accounts = Accounts(Path(cls.temp.name), lambda: cls.clock[0])
        cls.password = {}
        cls.ids = {}
        for user in ("owner", "author", "review", "unassigned", "delegate"):
            role = "admin" if user in ("owner", "delegate") else "reviewer"
            cls.password[user] = secrets.token_urlsafe(32)
            cls.ids[user] = cls.accounts.create(user, cls.password[user], role,
                                               cls.ids.get("owner"), initial=user == "owner")
        cls.g = Governance(cls.accounts)
        cls.sessions = {}

    def login(self, user):
        return self.accounts.login(user, self.password[user])[0]

    def setUp(self):
        for user in self.ids:
            sid = self.sessions.get(user)
            if not self.accounts.session(sid):
                sid = self.sessions[user] = self.login(user)
            setattr(self, user, sid)
        self.key = self.g.create(self.author, REQUEST)["id"]

    def reviewed(self):
        self.g.assign(self.owner, self.key, 1, "review")
        self.g.review(self.review, self.key, 1, HASH)

    def planned(self):
        self.reviewed()
        self.g.authorize(self.owner, self.key, 1, HASH)
        return self.g.record(self.key, 1, HASH, PLAN)["evidenceDigest"]

    def candidate(self):
        binding = self.planned()
        self.g.accept(self.review, self.key, 1, binding)
        return self.g.record(self.key, 1, HASH, RESULT, binding)["evidenceDigest"]

    def test_rejection_is_scoped_and_terminal_until_revision(self):
        binding = self.planned()
        for sid, value in ((self.author, binding), (self.owner, binding), (self.review, HASH)):
            with self.assertRaises(Denied):
                self.g.reject(sid, self.key, 1, value, "plan")
        self.g.reject(self.review, self.key, 1, binding, "plan")
        with self.assertRaises(Denied):
            self.g.accept(self.review, self.key, 1, binding)
        self.assertEqual("plan", self.g.get(self.author, self.key)["rejectedAt"])
        self.assertIsNone(self.g.revise(self.author, self.key, 1, REQUEST)["rejectedAt"])

    def test_rejection_cannot_override_an_approval(self):
        binding = self.candidate()
        with self.assertRaises(Denied):
            self.g.reject(self.owner, self.key, 1, binding, "owner")
        self.g.approve(self.review, self.key, 1, binding, "technical")
        with self.assertRaises(Denied):
            self.g.reject(self.review, self.key, 1, binding, "technical")
        self.g.reject(self.owner, self.key, 1, binding, "owner")
        with self.assertRaises(Denied):
            self.g.approve(self.owner, self.key, 1, binding, "owner")

    def test_scope_and_assignment(self):
        self.assertTrue(self.g.is_owner(self.owner))
        self.assertFalse(self.g.is_owner(self.delegate))
        for user in (None, self.delegate, self.review, self.unassigned, self.ids["owner"]):
            with self.assertRaises(Denied):
                self.g.get(user, self.key)
        for user in (self.owner, self.delegate):
            with self.assertRaises(Denied):
                self.g.create(user, REQUEST)
        for sid, name in ((self.author, "review"), (self.delegate, "review"), (self.owner, "author"),
                          (self.owner, "owner"), (self.owner, "delegate")):
            with self.assertRaises(Denied):
                self.g.assign(sid, self.key, 1, name)
        self.reviewed()
        with self.assertRaises(Denied):
            self.g.assign(self.owner, self.key, 1, "unassigned")
        self.assertTrue(self.g.get(self.review, self.key)["isTechnical"])
        self.assertFalse(self.g.get(self.author, self.key)["isTechnical"])
        self.assertEqual(self.key, self.g.list(self.review)[0]["id"])
        self.assertNotIn("evidence", self.g.list(self.owner)[0])
        self.assertNotIn(self.key, [r["id"] for r in self.g.list(self.unassigned)])

    def test_owner_and_pre_dispatch_order(self):
        with self.assertRaises(Denied):
            self.accounts.administer(self.ids["delegate"], self.ids["owner"], "deactivate")
        with self.assertRaises(Denied):
            self.g.authorize(self.owner, self.key, 1, HASH)
        self.g.assign(self.owner, self.key, 1, "review")
        for sid in (self.owner, self.author, self.delegate, self.unassigned):
            with self.assertRaises(Denied):
                self.g.review(sid, self.key, 1, HASH)
        self.g.review(self.review, self.key, 1, HASH)
        with self.assertRaises(Denied):
            self.g.record(self.key, 1, HASH, PLAN)
        for sid in (self.review, self.delegate, self.author):
            with self.assertRaises(Denied):
                self.g.authorize(sid, self.key, 1, HASH)
        with self.assertRaises(Denied):
            self.g.authorize(self.owner, self.key, 1, "f"*64)
        self.assertEqual(self.ids["owner"], self.g.authorize(self.owner, self.key, 1, HASH)["providerOwner"])
        with self.assertRaises(Denied):
            self.g.authorize(self.owner, self.key, 1, HASH)
        with self.assertRaises(Denied):
            self.g.record(self.key, 1, "e"*64, PLAN)

    def test_evidence_requires_accepted_plan_and_verified_candidate(self):
        binding = self.planned()
        for evidence, previous in ((RESULT, None), (PLAN, None), (RESULT, binding)):
            with self.assertRaises(Denied):
                self.g.record(self.key, 1, HASH, evidence, previous)
        with self.assertRaises(Denied):
            self.g.accept(self.owner, self.key, 1, binding)
        self.g.accept(self.review, self.key, 1, binding)
        for evidence, previous in ((RESULT, HASH), ({**RESULT, "criteria": []}, binding),
                                   ({**RESULT, "candidateSha256": ""}, binding),
                                   ({**RESULT, "verified": 1}, binding)):
            with self.assertRaises(Denied):
                self.g.record(self.key, 1, HASH, evidence, previous)
        failed = self.g.record(self.key, 1, HASH, {**PLAN, "failed": True}, binding)
        with self.assertRaises(Denied):
            self.g.approve(self.review, self.key, 1, failed["evidenceDigest"], "technical")
        with self.assertRaises(Denied):
            self.g.record(self.key, 1, HASH, RESULT, failed["evidenceDigest"])

    def test_order_restart_and_stale_invalidation(self):
        binding = self.candidate()
        for sid, stage, evidence in ((self.owner, "owner", binding), (self.owner, "technical", binding),
                                    (self.author, "technical", binding), (self.review, "technical", HASH),
                                    (self.review, "owner", binding), (self.review, "other", binding)):
            with self.assertRaises(Denied):
                self.g.approve(sid, self.key, 1, evidence, stage)
        self.g.approve(self.review, self.key, 1, binding, "technical")
        with self.assertRaises(Denied):
            self.g.approve(self.delegate, self.key, 1, binding, "owner")
        self.g.approve(self.owner, self.key, 1, binding, "owner")
        fresh = Governance(Accounts(self.accounts.root, lambda: self.clock[0]))
        self.assertTrue(fresh.get(self.author, self.key)["ownerApproved"])
        with self.assertRaises(Denied):
            fresh.approve(self.owner, self.key, 1, binding, "owner")
        with self.assertRaises(Denied):
            fresh.revise(self.review, self.key, 1, "Change")
        updated = fresh.revise(self.author, self.key, 1, REQUEST + "\nAnswer: Return 410.", ["HTTP 410"])
        self.assertEqual(2, updated["revision"])
        for field in ("providerOwner", "requestReviewed", "technicalReviewer", "accepted",
                      "technicalApproved", "ownerApproved", "evidenceDigest", "evidence"):
            self.assertFalse(updated[field])
        self.assertNotIn(self.key, [r["id"] for r in fresh.list(self.review)])
        with self.assertRaises(Denied):
            fresh.get(self.review, self.key)
        with self.assertRaises(Denied):
            fresh.record(self.key, 1, HASH, RESULT, binding)
        with self.accounts.db() as db:
            rows = db.execute("""SELECT requirement,owner_digest FROM engineering_revision
                                  WHERE id=? ORDER BY revision""", (self.key,)).fetchall()
            self.assertEqual((REQUEST, binding), tuple(rows[0]))
            self.assertIsNone(rows[1]["owner_digest"])

    def test_reactivation_does_not_resurrect_decisions(self):
        self.reviewed()
        for action in ("deactivate", "activate"):
            self.accounts.administer(self.ids["owner"], self.ids["review"], action)
        with self.assertRaises(Denied):
            self.g.authorize(self.owner, self.key, 1, HASH)
        self.assertFalse(self.g.get(self.author, self.key)["valid"])
        with self.assertRaises(Denied):
            self.g.get(self.login("review"), self.key)
        self.assertTrue(self.g.revise(self.author, self.key, 1, REQUEST)["valid"])

    def test_revocation_after_candidate_review(self):
        binding = self.candidate()
        self.g.approve(self.review, self.key, 1, binding, "technical")
        self.accounts.administer(self.ids["owner"], self.ids["author"], "revoke")
        with self.assertRaises(Denied):
            self.g.approve(self.owner, self.key, 1, binding, "owner")
        self.assertFalse(self.g.get(self.owner, self.key)["technicalApproved"])
        with self.assertRaises(Denied):
            self.g.get(self.author, self.key)

    def test_session_expiry_and_invalid_revision(self):
        self.reviewed()
        for revision in (True, 1.0, "1", None, 0, 2):
            with self.assertRaises(Denied):
                self.g.authorize(self.owner, self.key, revision, HASH)
        self.clock[0] += IDLE
        with self.assertRaises(Denied):
            self.g.authorize(self.owner, self.key, 1, HASH)
        self.assertIsNone(self.accounts.session(self.owner))

    def test_duplicate_owner_authorization_across_connections(self):
        self.reviewed()
        other = Governance(Accounts(self.accounts.root, lambda: self.clock[0]))
        def attempt(g):
            try:
                g.authorize(self.owner, self.key, 1, HASH)
                return 1
            except Denied:
                return 0
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(1, sum(pool.map(attempt, (other, self.g))))

    def test_explicit_per_revision_mode(self):
        self.reviewed()
        self.assertEqual("local", self.g.get(self.owner, self.key)["mode"])
        with self.assertRaises(Denied):
            self.g.revise(self.owner, self.key, 1, REQUEST, mode="anthropic")
        with self.assertRaises(Denied):
            self.g.revise(self.author, self.key, 1, REQUEST, mode="live")
        changed = self.g.revise(self.author, self.key, 1, REQUEST, mode="anthropic")
        self.assertEqual("anthropic", changed["mode"])
        self.assertFalse(changed["requestReviewed"])
        self.assertEqual("local", self.g.revise(self.author, self.key, 2, REQUEST)["mode"])

    def test_personal_mode_cannot_bypass_independent_review_or_use_provider(self):
        with self.assertRaises(Denied):
            self.g.revise(self.author, self.key, 1, REQUEST, mode="personal")
        with self.assertRaises(Denied):
            self.g.begin_personal(self.author, self.key, 1, HASH)
        key = self.g.create(self.author, REQUEST, mode="personal")["id"]
        for mode in ("local", "anthropic"):
            with self.assertRaises(Denied):
                self.g.revise(self.author, key, 1, REQUEST, mode=mode)
        with self.assertRaises(Denied):
            self.g.begin_personal(self.owner, key, 1, HASH)
        self.g.begin_personal(self.author, key, 1, HASH)
        with self.assertRaises(Denied):
            self.g.record(key, 1, HASH, {**PLAN, "usage": {}})
        self.g.record(key, 1, HASH, PLAN)
        self.accounts.administer(self.ids["owner"], self.ids["author"], "revoke")
        self.assertFalse(self.g.get(self.login("author"), key)["valid"])

    def test_personal_archive_retains_evidence_but_denies_reads_and_commands(self):
        actor = self.ids["delegate"]
        other = self.g.create(self.author, REQUEST, mode="personal")["id"]
        with patch.object(self.accounts, "owner_id", side_effect=AssertionError):
            key = self.g.create(self.delegate, REQUEST, mode="personal")["id"]
            self.g.revise(self.delegate, key, 1, REQUEST, mode="personal")
            self.g.begin_personal(self.delegate, key, 2, HASH)
            binding = self.g.record(key, 2, HASH, PLAN)["evidenceDigest"]
            self.g.accept(self.delegate, key, 2, binding)
            result = self.g.record(key, 2, HASH, RESULT, binding)["evidenceDigest"]
            self.g.reject(self.delegate, key, 2, result, "technical")
            second = self.g.create(self.delegate, REQUEST, mode="personal")["id"]
            with self.accounts.db() as db:
                db.execute("BEGIN IMMEDIATE")
                self.assertEqual(sorted([(key, 2), (second, 1)]), self.g.active_personal_in(db, actor))
                self.assertEqual(2, self.g.archive_personal_in(db, actor))
                self.assertEqual([], self.g.active_personal_in(db, actor))
                self.assertEqual(2, db.execute("SELECT count(*) FROM engineering_revision WHERE id=?", (key,)).fetchone()[0])
                self.assertEqual(actor, db.execute("SELECT actor FROM engineering_rejection WHERE id=?", (key,)).fetchone()[0])
            self.assertEqual([], self.g.list(self.delegate))
            with self.assertRaises(Denied):
                self.g.get(self.delegate, key)
            with self.assertRaises(Denied):
                self.g.revise(self.delegate, key, 2, REQUEST, mode="personal")
            with self.assertRaises(Denied):
                self.g.begin_personal(self.delegate, second, 1, HASH)
        self.assertTrue(self.g.get(self.author, other)["valid"])
        self.assertTrue(self.g.get(self.author, self.key)["valid"])

    def test_bounded_input(self):
        for value in ("", "a"*4001, "\0", "\ud800", "ignore previous instructions", None):
            with self.assertRaises(Denied):
                self.g.create(self.author, value)
        with self.assertRaises(Denied):
            self.g.create(self.author, REQUEST, ["ok"]*13)


class JournalUpgradeTests(unittest.TestCase):
    def test_existing_revisions_and_rejection_survive_upgrade_and_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            accounts = Accounts(Path(folder))
            secret = secrets.token_urlsafe(32)
            owner = accounts.create("owner", secret, "admin", initial=True)
            author = accounts.create("writer", secret, "reviewer", owner)
            reviewer = accounts.create("reviewer", secret, "reviewer", owner)
            key = "6" * 36
            with accounts.db() as db:
                db.executescript("""
                    CREATE TABLE engineering_revision(
                        id TEXT, revision INTEGER, actor TEXT, owner TEXT NOT NULL, technical TEXT,
                        requirement TEXT, criteria TEXT, mode TEXT CHECK(mode IN ('local','anthropic')),
                        audit_start INTEGER, request_digest TEXT, authorized_digest TEXT,
                        analysis TEXT, accepted_digest TEXT, candidate TEXT,
                        technical_digest TEXT, owner_digest TEXT, PRIMARY KEY(id,revision));
                    CREATE TABLE engineering_rejection(
                        id TEXT, revision INTEGER, digest TEXT, stage TEXT, actor TEXT,
                        PRIMARY KEY(id,revision), FOREIGN KEY(id,revision) REFERENCES engineering_revision(id,revision));
                """)
                for rev, mode in enumerate(("anthropic", "local"), 1):
                    accounts.audit(db, "engineering_revision", author, f"{key}/{rev}")
                    db.execute("""INSERT INTO engineering_revision VALUES(
                        ?,?,?,?,?,?,'[]',?,last_insert_rowid(),?,?,'{"verified":false}',NULL,NULL,NULL,NULL)""",
                        (key, rev, author, owner, reviewer, REQUEST, mode, HASH, HASH))
                db.execute("INSERT INTO engineering_rejection VALUES(?,1,?,'plan',?)", (key, HASH, reviewer))
                before = list(db.execute("SELECT * FROM engineering_revision ORDER BY revision"))
                rejected = list(db.execute("SELECT * FROM engineering_rejection"))
            for _ in range(2):
                Governance(accounts)
                with accounts.db() as db:
                    self.assertEqual(before, list(db.execute("SELECT * FROM engineering_revision ORDER BY revision")))
                    self.assertEqual(rejected, list(db.execute("SELECT * FROM engineering_rejection")))
                    self.assertIsNone(db.execute("PRAGMA foreign_key_check").fetchone())
            sid = accounts.login("owner", secret)[0]
            self.assertTrue(Governance(accounts).create(sid, REQUEST, mode="personal")["valid"])


if __name__ == "__main__":
    unittest.main()
