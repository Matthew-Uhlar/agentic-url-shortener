"""Private revision and decision journal for authenticated engineering requests.

Only the gateway may call record(), with independently validated server evidence.
No decision in this store substitutes for a paid ledger claim, verifier result,
or repository release. Approval identities come from a current bearer session.
"""
from contextlib import contextmanager
import hashlib
import json
import re
import uuid

from accounts import Denied, name
from intake import clean, INJECTION


def require(condition):
    if not condition:
        raise Denied("Invalid or unauthorized engineering operation.")


def digest(value):
    require(type(value) is str and re.fullmatch("[a-f0-9]{64}", value))
    return value


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(row, stage, body):
    # Bind the exact evidence, request, stage and principals. Identical test
    # results in another revision can never legitimize an old browser action.
    binding = [row[k] for k in ("id", "revision", "actor", "owner", "technical",
                                "requirement", "criteria", "mode", "request_digest")]
    return hashlib.sha256(canonical([*binding, stage, body]).encode()).hexdigest()


REVIEWER_REQUEST = "Reviewer-authorized Anthropic feature v1"


def reviewer_request(row):
    return row["mode"] == "personal" and row["criteria"][:1] == [REVIEWER_REQUEST]


class Governance:
    def __init__(self, accounts, *, current_inputs=None):
        self.accounts = accounts
        self.current_inputs = current_inputs
        with accounts.db() as db:
            # SQLite cannot widen the original mode/owner CHECKs in place. Keep
            # foreign keys on and migrate the parent and child in one transaction.
            db.execute("BEGIN IMMEDIATE")
            legacy = any(c["name"] == "owner" and c["notnull"]
                         for c in db.execute("PRAGMA table_info(engineering_revision)"))
            if legacy:
                db.execute("ALTER TABLE engineering_revision RENAME TO prior_revision")
                had_rejections = bool(db.execute("PRAGMA table_info(engineering_rejection)").fetchone())
                if had_rejections:
                    db.execute("ALTER TABLE engineering_rejection RENAME TO prior_rejection")
            db.execute("""
                CREATE TABLE IF NOT EXISTS engineering_revision(
                    id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>0),
                    actor TEXT NOT NULL REFERENCES account(id),
                    owner TEXT REFERENCES account(id),
                    technical TEXT REFERENCES account(id),
                    requirement TEXT NOT NULL, criteria TEXT NOT NULL,
                    mode TEXT NOT NULL CHECK(mode IN ('local','anthropic','personal')),
                    audit_start INTEGER NOT NULL REFERENCES audit(id),
                    request_digest TEXT, authorized_digest TEXT,
                    analysis TEXT, accepted_digest TEXT, candidate TEXT,
                    technical_digest TEXT, owner_digest TEXT,
                    PRIMARY KEY(id,revision),
                    CHECK((mode='personal' AND owner IS NULL AND technical IS NULL
                           AND authorized_digest IS NULL AND owner_digest IS NULL)
                       OR (mode<>'personal' AND owner IS NOT NULL AND actor<>owner
                           AND technical<>actor AND technical<>owner))
                );
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS engineering_rejection(
                    id TEXT NOT NULL, revision INTEGER NOT NULL, digest TEXT NOT NULL,
                    stage TEXT NOT NULL CHECK(stage IN ('plan','technical','owner')),
                    actor TEXT NOT NULL REFERENCES account(id),
                    PRIMARY KEY(id,revision),
                    FOREIGN KEY(id,revision) REFERENCES engineering_revision(id,revision)
                );
            """)
            if legacy:
                db.execute("INSERT INTO engineering_revision SELECT * FROM prior_revision")
                if had_rejections:
                    db.execute("INSERT INTO engineering_rejection SELECT * FROM prior_rejection")
                    db.execute("DROP TABLE prior_rejection")
                db.execute("DROP TABLE prior_revision")
                require(not db.execute("PRAGMA foreign_key_check").fetchone())
            db.execute("""CREATE TABLE IF NOT EXISTS engineering_archive(
                id TEXT PRIMARY KEY, actor TEXT NOT NULL REFERENCES account(id))""")

    @staticmethod
    def active_personal_in(db, actor):
        return [tuple(r) for r in db.execute("""
            SELECT id, max(revision) FROM engineering_revision r
            WHERE actor=? AND mode='personal'
              AND NOT EXISTS (SELECT 1 FROM engineering_archive a WHERE a.id=r.id)
            GROUP BY id ORDER BY id""", (actor,))]

    @staticmethod
    def archive_personal_in(db, actor):
        """Called only inside the authenticated restore transaction. Retain all evidence."""
        rows = Governance.active_personal_in(db, actor)
        db.executemany("INSERT INTO engineering_archive(id,actor) VALUES(?,?)",
                       ((key, actor) for key, _ in rows))
        return len(rows)

    @contextmanager
    def _authenticated(self, sid):
        with self.accounts.db() as db:
            db.execute("BEGIN IMMEDIATE")
            user = self.accounts.session_in(db, sid)
            if user is None:
                db.commit()  # Preserve any expiration or revocation.
                raise Denied("Sign in again.")
            yield db, user["id"]

    def is_owner(self, sid):
        with self._authenticated(sid) as (db, actor):
            return actor == self.accounts.owner_id(db)

    @staticmethod
    def _current(db, key, revision=None):
        require(type(key) is str and len(key) == 36)
        row = db.execute("""SELECT * FROM engineering_revision r WHERE id=?
                            AND NOT EXISTS (SELECT 1 FROM engineering_archive a WHERE a.id=r.id)
                            ORDER BY revision DESC LIMIT 1""", (key,)).fetchone()
        require(row is not None)
        if revision is not None:
            require(type(revision) is int and row["revision"] == revision)
        return row

    def _valid(self, db, row):
        if self.current_inputs and row["analysis"] and not self.current_inputs(json.loads(row["analysis"])):
            return False
        return self._participants_valid(db, row)

    def _participants_valid(self, db, row):
        """Also required when starting a fresh revision from historical text."""
        personal = row["mode"] == "personal"
        if not personal and row["owner"] != self.accounts.owner_id(db):
            return False
        for principal, role in (("actor", "reviewer"), ("technical", "reviewer"), ("owner", "admin")):
            account = row[principal]
            if account is None:
                continue
            current = db.execute("SELECT role FROM account WHERE id=? AND active=1", (account,)).fetchone()
            if not current or current["role"] not in (("admin", "reviewer") if personal else (role,)):
                return False
            if db.execute("""SELECT 1 FROM audit WHERE target=? AND id>?
                             AND event IN ('account_revoke','account_deactivate','account_activate')
                             LIMIT 1""",
                          (account, row["audit_start"])).fetchone():
                return False
        return True

    def _view(self, db, row, actor, summary=False):
        valid = self._valid(db, row)
        technical = actor == row["technical"] and valid
        require(actor in (row["actor"], row["owner"]) or technical)
        analysis, candidate = row["analysis"], row["candidate"]
        plan = fingerprint(row, "analysis", analysis) if analysis else None
        result = fingerprint(row, "candidate", candidate) if candidate else None
        personal = row["mode"] == "personal"
        started = valid and bool(row["request_digest"])
        reviewed = started and not personal
        authorized = started and (personal or row["authorized_digest"] == row["request_digest"])
        accepted = authorized and bool(plan) and row["accepted_digest"] == plan
        approved = accepted and bool(result) and row["technical_digest"] == result
        refusal = db.execute("SELECT stage FROM engineering_rejection WHERE id=? AND revision=?",
                             (row["id"], row["revision"])).fetchone()
        value = dict(rejectedAt=refusal["stage"] if refusal else None, id=row["id"], revision=row["revision"], actor=row["actor"], mode=row["mode"],
                     isOwner=actor == row["owner"], isTechnical=technical, valid=valid,
                     technicalReviewer=row["technical"], requirement=row["requirement"],
                     criteria=json.loads(row["criteria"]), requestDigest=row["request_digest"],
                     requestReviewed=reviewed, providerOwner=row["owner"] if authorized else None,
                     evidenceDigest=result or plan, accepted=accepted, technicalApproved=approved,
                     ownerApproved=approved and row["owner_digest"] == result)
        if not summary:
            value["evidence"] = json.loads(candidate or analysis or "null")
        return value

    def get(self, sid, key):
        with self._authenticated(sid) as (db, actor):
            return self._view(db, self._current(db, key), actor)

    def list(self, sid):
        with self._authenticated(sid) as (db, actor):
            rows = db.execute("""SELECT * FROM engineering_revision r
                WHERE ? IN (actor,owner,technical)
                AND NOT EXISTS (SELECT 1 FROM engineering_archive a WHERE a.id=r.id)
                AND NOT EXISTS (SELECT 1 FROM engineering_revision n
                                WHERE n.id=r.id AND n.revision>r.revision)
                ORDER BY audit_start DESC LIMIT 50""", (actor,))
            return [self._view(db, row, actor, summary=True) for row in rows
                    if actor != row["technical"] or self._valid(db, row)]

    def _insert(self, db, actor, key, revision, requirement, criteria, mode):
        require(mode in ("local", "anthropic", "personal"))
        if mode != "personal":
            require(db.execute("SELECT 1 FROM account WHERE id=? AND role='reviewer'", (actor,)).fetchone())
        require(type(criteria) in (list, tuple) and len(criteria) <= 12)
        try:
            requirement = clean(requirement, 4000, multiline=True)
            criteria = [clean(c, 400) for c in criteria]
            require(len(canonical([requirement, criteria])) <= 7000)
            for field in (requirement, *criteria):
                require(field and not INJECTION.search(field))
                field.encode("utf-8")
        except ValueError:
            raise Denied("Invalid requirement or criteria.") from None
        self.accounts.audit(db, "engineering_revision", actor, f"{key}/{revision}")
        db.execute("""INSERT INTO engineering_revision
                      (id,revision,actor,owner,requirement,criteria,mode,audit_start)
                      VALUES(?,?,?,?,?,?,?,last_insert_rowid())""",
                   (key, revision, actor, None if mode == "personal" else self.accounts.owner_id(db),
                    requirement, canonical(criteria), mode))
        return self._view(db, self._current(db, key), actor)

    def create(self, sid, requirement, criteria=(), mode="local"):
        with self._authenticated(sid) as (db, actor):
            return self._insert(db, actor, str(uuid.uuid4()), 1, requirement, criteria, mode)

    def revise(self, sid, key, revision, requirement, criteria=(), mode="local"):
        with self._authenticated(sid) as (db, actor):
            row = self._current(db, key, revision)
            require(actor == row["actor"] and type(revision) is int)
            require((mode == "personal") == (row["mode"] == "personal"))
            return self._insert(db, actor, key, revision + 1, requirement, criteria, mode)

    @contextmanager
    def _action(self, sid, key, revision, principal):
        with self._authenticated(sid) as (db, actor):
            require(type(revision) is int)
            row = self._current(db, key, revision)
            if principal == "decision":
                principal = "actor" if row["mode"] == "personal" else "technical"
            require(actor == row[principal] and self._valid(db, row))
            view = self._view(db, row, actor)
            require(not view["rejectedAt"])
            yield db, view

    def _set(self, db, row, actor, column, value):
        # Column names are constants from the methods below, never request data.
        key, revision = row["id"], row["revision"]
        changed = db.execute(f"""UPDATE engineering_revision SET {column}=?
                                 WHERE id=? AND revision=? AND {column} IS NULL""",
                             (value, key, revision))
        require(changed.rowcount == 1)
        self.accounts.audit(db, "engineering_" + column, actor, f"{key}/{revision}")
        return self._view(db, self._current(db, key), actor or row["actor"])

    def assign(self, sid, key, revision, username):
        with self._action(sid, key, revision, "owner") as (db, row):
            tech = db.execute("""SELECT id FROM account WHERE username=?
                                 AND role='reviewer' AND active=1""", (name(username),)).fetchone()
            require(tech and row["actor"] != tech["id"])
            owner = self.accounts.owner_id(db)
            result = self._set(db, row, owner, "technical", tech["id"])
            require(result["valid"])
            return result

    def review(self, sid, key, revision, request_digest):
        with self._action(sid, key, revision, "technical") as (db, row):
            return self._set(db, row, row["technicalReviewer"], "request_digest", digest(request_digest))

    def begin_personal(self, sid, key, revision, request_digest, *, run=False):
        with self._action(sid, key, revision, "actor") as (db, row):
            require(row["mode"] == "personal")
            if run:
                self.accounts.require_admin(db, row["actor"])
                self.accounts.audit(db, "engineering_personal_run", row["actor"], f"{key}/{revision}")
            return self._set(db, row, row["actor"], "request_digest", digest(request_digest))

    def authorize(self, sid, key, revision, request_digest):
        with self._action(sid, key, revision, "owner") as (db, row):
            require(row["requestReviewed"] and row["requestDigest"] == digest(request_digest))
            return self._set(db, row, self.accounts.owner_id(db), "authorized_digest", request_digest)

    def record(self, key, revision, request_digest, evidence, previous_digest=None):
        """Server-only. Append the analysis, then the exact accepted plan's result."""
        with self.accounts.db() as db:
            db.execute("BEGIN IMMEDIATE")
            require(type(revision) is int)
            source = self._current(db, key, revision)
            row = self._view(db, source, source["actor"])
            require(not row["rejectedAt"] and row["valid"] and row["requestDigest"] == digest(request_digest))
            require(row["mode"] == "personal" or row["providerOwner"])
            require(type(evidence) is dict and type(evidence.get("verified")) is bool)
            if row["mode"] == "personal":
                if reviewer_request(row):
                    require(self.accounts.reviewer_identity(db) == row["actor"])
                    require(evidence.get("usage") is not None)
                else:
                    require(evidence.get("usage") is None)
            body = canonical(evidence)
            require(len(body) <= 128_000)
            if previous_digest is None:
                require(not evidence["verified"])
                return self._set(db, row, None, "analysis", body)
            require(row["accepted"] and digest(previous_digest) == row["evidenceDigest"])
            for k, v in row["evidence"].items():
                if k != "verified":
                    require(k in evidence and canonical(evidence[k]) == canonical(v))
            if evidence["verified"]:
                digest(evidence.get("candidateSha256"))
            return self._set(db, row, None, "candidate", body)

    def accept(self, sid, key, revision, evidence_digest):
        with self._action(sid, key, revision, "decision") as (db, row):
            require(row["evidenceDigest"] == digest(evidence_digest))
            return self._set(db, row, row["technicalReviewer"] or row["actor"], "accepted_digest", evidence_digest)

    def reject(self, sid, key, revision, evidence_digest, stage):
        require(stage in ("plan", "technical", "owner"))
        principal = "owner" if stage == "owner" else "decision"
        with self._action(sid, key, revision, principal) as (db, row):
            require(row["evidenceDigest"] == digest(evidence_digest) and not row["ownerApproved"])
            if stage == "plan":
                require(not row["accepted"] and not row["evidence"]["verified"])
            else:
                require(row["accepted"] and row["evidence"]["verified"] is True)
                require(row["technicalApproved"] == (stage == "owner"))
            actor = self.accounts.owner_id(db) if principal == "owner" else row["technicalReviewer"] or row["actor"]
            db.execute("INSERT INTO engineering_rejection VALUES(?,?,?,?,?)",
                       (key, revision, evidence_digest, stage, actor))
            self.accounts.audit(db, "engineering_rejected_" + stage, actor, f"{key}/{revision}")

    def approve(self, sid, key, revision, evidence_digest, stage):
        require(stage in ("technical", "owner"))
        with self._action(sid, key, revision, "decision" if stage == "technical" else stage) as (db, row):
            require(row["accepted"] and row["evidenceDigest"] == digest(evidence_digest))
            require(row["evidence"]["verified"] is True)
            if stage == "technical":
                return self._set(db, row, row["technicalReviewer"] or row["actor"], "technical_digest", evidence_digest)
            require(row["technicalApproved"])
            return self._set(db, row, self.accounts.owner_id(db), "owner_digest", evidence_digest)
