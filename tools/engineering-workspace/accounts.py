"""Local account store; Argon2id credentials, opaque revocable sessions, bounded login work."""
from contextlib import contextmanager
import base64
import hashlib
import hmac
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
import uuid

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, InvalidHashError
from argon2.low_level import Type, hash_secret_raw

NAME = re.compile(r"[a-z][a-z0-9_.-]{2,31}")
SESSION_TOKEN = re.compile(r"ws2_[A-Za-z0-9_-]{43}")
ROLES = {"admin", "reviewer"}
IDLE = 1800
ABSOLUTE = 28800
MAX_USERS = 12
HASHER = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=1, hash_len=32, salt_len=16, type=Type.ID)
OTP = re.compile(r"[0-9]{6}")

class Denied(ValueError):
    pass

def token():
    return secrets.token_urlsafe(32)

def sha(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()

def _authenticator_key(password, account_id, salt):
    # Independent random salt and domain. Neither the login verifier nor the
    # database alone supplies the TOTP secret. Never persist the derived key.
    return hash_secret_raw(password.encode("utf-8"),
                           b"workspace-totp-v1\x00" + account_id.encode("ascii") + salt,
                           time_cost=3, memory_cost=65536, parallelism=1, hash_len=20, type=Type.ID)

def _totp(key, step):
    # RFC 6238, common authenticator defaults (HMAC-SHA1, six digits, 30 s).
    mac = hmac.digest(key, step.to_bytes(8, "big"), "sha1")
    offset = mac[-1] & 15
    number = int.from_bytes(mac[offset:offset+4], "big") & 0x7fffffff
    return f"{number % 1_000_000:06d}"

def _match(key, otp, now):
    if not isinstance(otp, str) or not OTP.fullmatch(otp):
        return None
    step = now // 30
    return max((i for i in (step - 1, step) if i >= 0 and
                hmac.compare_digest(_totp(key, i), otp)), default=None)

def name(value):
    if not isinstance(value, str) or not NAME.fullmatch(value.lower()):
        raise Denied("Use a 3–32 character account name.")
    return value.lower()

def password_ok(value):
    if not isinstance(value, str) or not 12 <= len(value) <= 128 or len(value.encode("utf-8")) > 512:
        raise Denied("Use a password of 12–128 characters.")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise Denied("Password contains a control character.")
    return value

class Accounts:
    def __init__(self, directory, clock=time.time, *, require_admin_mfa=False):
        if type(require_admin_mfa) is not bool:
            raise Denied("Invalid MFA policy.")
        self.require_admin_mfa = require_admin_mfa
        self.root = directory.expanduser().absolute()
        if self.root.is_symlink():
            raise Denied("Account directory must not be a symbolic link.")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root = self.root.resolve(strict=True)
        if os.name != "posix" or self.root.stat().st_uid != os.getuid() or self.root.stat().st_mode & 0o077:
            raise Denied("Use a Unix account directory owned by the operator with mode 0700.")
        self.path = self.root / "accounts.sqlite3"
        if self.path.exists() and (self.path.is_symlink() or not self.path.is_file() or
                self.path.stat().st_uid != os.getuid() or self.path.stat().st_mode & 0o077):
            raise Denied("Account database permissions are not private.")
        if not self.path.exists():
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        self.clock = clock
        self.lock = threading.RLock()
        self.login_lock = threading.Lock()
        self.dummy = HASHER.hash(token())
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS account(
                    id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('admin','reviewer')),
                    active INTEGER NOT NULL CHECK(active IN (0,1)), created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS session(
                    digest TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES account(id),
                    csrf TEXT NOT NULL, issued INTEGER NOT NULL, touched INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS admin_factor(
                    account_id TEXT PRIMARY KEY REFERENCES account(id),
                    salt BLOB NOT NULL CHECK(length(salt)=32), last_step INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS verified_session(
                    digest TEXT PRIMARY KEY REFERENCES session(digest) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS remote_failure(
                    at INTEGER NOT NULL, client TEXT NOT NULL, principal TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit(
                    id INTEGER PRIMARY KEY, at INTEGER NOT NULL, actor TEXT,
                    event TEXT NOT NULL, target TEXT
                );
                CREATE INDEX IF NOT EXISTS audit_target ON audit(target, event, id);
                CREATE INDEX IF NOT EXISTS audit_failures ON audit(at) WHERE event='login_failed';
                CREATE INDEX IF NOT EXISTS single_account ON audit(event) WHERE event='single_account';
            """)

    @contextmanager
    def db(self):
        # Serialize transactions in-process. Never expose SQL or the DB file to browsers.
        with self.lock:
            conn = sqlite3.connect(self.path, timeout=5)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA foreign_keys=ON")
                with conn:
                    yield conn
            finally:
                conn.close()

    def audit(self, db, event, actor=None, target=None):
        db.execute("INSERT INTO audit(at,actor,event,target) VALUES(?,?,?,?)",
                   (int(self.clock()), actor, event, target))

    def count(self):
        with self.db() as db:
            return db.execute("SELECT count(*) FROM account").fetchone()[0]

    def create(self, username, password, role, actor=None, initial=False, *, single_account=False):
        username = name(username)
        password_ok(password)
        if role not in ROLES:
            raise Denied("Unknown role.")
        if single_account and (not initial or self.require_admin_mfa):
            raise Denied("Single-account setup is for a new local installation.")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if initial:
                if actor is not None or db.execute("SELECT count(*) FROM account").fetchone()[0] or role != "admin":
                    raise Denied("Initial administrator already provisioned.")
            else:
                self.require_admin(db, actor)
                if self.single_account(db):
                    raise Denied("This installation uses one administrator account.")
            if db.execute("SELECT count(*) FROM account").fetchone()[0] >= MAX_USERS:
                raise Denied("Account capacity reached.")
            identity = str(uuid.uuid4())
            try:
                db.execute("INSERT INTO account VALUES(?,?,?,?,1,?)",
                           (identity, username, HASHER.hash(password), role, int(self.clock())))
            except sqlite3.IntegrityError as exc:
                raise Denied("Account could not be created.") from exc
            self.audit(db, "account_created", actor, identity)
            if single_account:
                self.audit(db, "single_account", identity)
            return identity

    @staticmethod
    def single_account(db):
        return db.execute("SELECT 1 FROM audit WHERE event='single_account' LIMIT 1").fetchone() is not None

    @staticmethod
    def owner_id(db):
        if Accounts.single_account(db):
            return None  # Hosting and MFA never confer provider authority.
        # The sole bootstrap event also identifies the owner in existing stores.
        # Administrator privileges alone do not confer spending or signoff rights.
        rows = db.execute("""SELECT target FROM audit WHERE actor IS NULL
                             AND event='account_created' LIMIT 2""").fetchall()
        if len(rows) != 1:
            raise Denied("Owner identity unavailable.")
        return rows[0]["target"]

    def require_admin(self, db, actor):
        row = db.execute("SELECT role,active FROM account WHERE id=?", (actor,)).fetchone()
        if not row or row["role"] != "admin" or not row["active"]:
            raise Denied("Administrator authorization required.")

    def reviewer_identity(self, db):
        # A migration may reference the deleted creator as actor and the
        # surviving reviewer as target. Never infer this authority from a name.
        rows = db.execute("""SELECT coalesce(target, actor) AS admin FROM audit
                             WHERE event='single_account' LIMIT 2""").fetchall()
        if (len(rows) != 1
                or db.execute("SELECT count(*) FROM account").fetchone()[0] != 1):
            raise Denied("Expected a single reviewer administrator.")
        admin = rows[0]["admin"]
        self.require_admin(db, admin)
        return admin

    def require_mfa_ready(self, *, disconnected=False):
        """Check legacy operator MFA or the disconnected single-reviewer identity."""
        if not self.require_admin_mfa or type(disconnected) is not bool:
            raise Denied("Administrator MFA policy is required.")
        with self.db() as db:
            db.execute("BEGIN")
            if self.single_account(db):
                if not disconnected:
                    raise Denied("The reviewer needs an explicitly scoped provider.")
                self.reviewer_identity(db)
                return
            admin = self.owner_id(db)
            self.require_admin(db, admin)
            if not db.execute("SELECT 1 FROM admin_factor WHERE account_id=?", (admin,)).fetchone():
                raise Denied("Enroll the administrator using the private terminal first.")

    def _verify(self, db, username, password, otp, *, enrolling=False, remote=False):
        # Called only under BEGIN IMMEDIATE. A failed attempt must commit its audit
        # event. This bounds guesses across threads, processes and restarts.
        at = int(self.clock())
        if (not remote and db.execute("""SELECT 1 FROM audit WHERE event='login_failed' AND at>?
                         LIMIT 1 OFFSET 5""", (at-60,)).fetchone()):
            raise Denied("Sign-in temporarily unavailable.")
        valid = (isinstance(username, str) and NAME.fullmatch(username.lower())
                 and isinstance(password, str) and len(password) <= 128
                 and not re.search(r"[\ud800-\udfff]", password))
        row = db.execute("""SELECT a.*,f.salt,f.last_step FROM account a LEFT JOIN
                            admin_factor f ON a.id=f.account_id WHERE a.username=?""",
                         (username.lower(),)).fetchone() if valid else None
        candidate = password if valid else ""
        try:
            verified = HASHER.verify(row["password_hash"] if row else self.dummy, candidate)
        except (VerificationError, InvalidHashError):
            verified = False
        enrolled = row and row["salt"] is not None
        step = None
        if isinstance(otp, str) and OTP.fullmatch(otp):
            # Do equivalent KDF work on well-formed attempts, including unknown users.
            key = _authenticator_key(candidate, row["id"] if row else "0"*36,
                                     row["salt"] if enrolled else bytes(32))
            step = _match(key, otp, int(self.clock()))
        if not row or not verified or not row["active"]:
            return None
        if not enrolling and self.single_account(db):
            return row if row["id"] == self.reviewer_identity(db) else None
        if enrolling and row["role"] != "admin":
            return None
        if enrolled:
            if step is None or not db.execute("""UPDATE admin_factor SET last_step=?
                    WHERE account_id=? AND last_step<?""", (step, row["id"], step)).rowcount:
                return None
        elif row["role"] == "admin" and self.require_admin_mfa and not enrolling:
            return None
        return row

    def enroll_admin(self, username, password, confirm, *, current_otp=None):
        """Private local CLI only. Rotation requires both existing factors."""
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._verify(db, username, password, current_otp, enrolling=True)
            if row is None:
                self.audit(db, "login_failed")
        if row is None:
            raise Denied("Administrator verification failed.")
        # Do not hold a write transaction while the operator sets up their app.
        salt = secrets.token_bytes(32)
        key = _authenticator_key(password, row["id"], salt)
        started = int(self.clock())
        code = confirm(base64.b32encode(key).decode("ascii"))
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            at = int(self.clock())
            step = _match(key, code, at)
            unchanged = db.execute("""SELECT 1 FROM account a LEFT JOIN admin_factor f
                ON a.id=f.account_id WHERE a.id=? AND a.active=1 AND a.role='admin'
                AND a.password_hash=? AND f.salt IS ?""",
                (row["id"], row["password_hash"], row["salt"])).fetchone()
            if step is None or not 0 <= at-started < 300 or not unchanged:
                raise Denied("Enrollment failed or expired.")
            db.execute("""INSERT INTO admin_factor(account_id,salt,last_step) VALUES(?,?,?)
                          ON CONFLICT(account_id) DO UPDATE SET salt=excluded.salt,
                          last_step=excluded.last_step""", (row["id"], salt, step))
            db.execute("DELETE FROM session WHERE account_id=?", (row["id"],))
            self.audit(db, "mfa_enrolled", row["id"])

    def login(self, username, password, previous=None, *, otp=None, client=None):
        if not self.login_lock.acquire(blocking=False):
            raise Denied("Sign-in temporarily unavailable.")
        try:
            with self.db() as db:
                db.execute("BEGIN IMMEDIATE")
                at = int(self.clock())
                if client is not None:
                    # Client is derived from a verified proxy peer. Never accept
                    # a login form field as an IP or use it as the only guard.
                    if not self.require_admin_mfa or not re.fullmatch("[a-f0-9]{4}", client):
                        raise Denied("Invalid remote context.")
                    normalized = username.lower() if isinstance(username, str) else ""
                    principal = sha(normalized if NAME.fullmatch(normalized) else "!")
                    db.execute("DELETE FROM remote_failure WHERE at<=?", (at-60,))
                    total, account, pair = db.execute("""SELECT count(*),
                        count(*) FILTER (WHERE principal=?),
                        count(*) FILTER (WHERE principal=? AND client=?)
                        FROM remote_failure""", (principal, principal, client)).fetchone()
                    if total >= 60 or account >= 12 or pair >= 6:
                        raise Denied("Sign-in temporarily unavailable.")
                row = self._verify(db, username, password, otp, remote=client is not None)
                if row is None:
                    if client is not None:
                        db.execute("INSERT INTO remote_failure VALUES(?,?,?)", (at, client, principal))
                        self.audit(db, "remote_login_failed")
                    else:
                        self.audit(db, "login_failed")
                    result = None
                else:
                    if previous and SESSION_TOKEN.fullmatch(previous):
                        db.execute("DELETE FROM session WHERE digest=?", (sha(previous),))
                    db.execute("DELETE FROM session WHERE touched<=? OR issued<=?", (at-IDLE, at-ABSOLUTE))
                    # At most three active sessions per account; revoke the oldest first.
                    old = db.execute("SELECT digest FROM session WHERE account_id=? ORDER BY issued DESC,rowid DESC", (row["id"],)).fetchall()
                    for entry in old[2:]:
                        db.execute("DELETE FROM session WHERE digest=?", (entry["digest"],))
                    sid, csrf = "ws2_" + token(), token()
                    db.execute("INSERT INTO session VALUES(?,?,?,?,?)", (sha(sid), row["id"], csrf, at, at))
                    if row["salt"] is not None and not self.single_account(db):
                        db.execute("INSERT INTO verified_session VALUES(?)", (sha(sid),))
                    self.audit(db, "login_succeeded", row["id"])
                    result = (sid, {"id": row["id"], "username": row["username"], "role": row["role"], "csrf": csrf})
            if result is None:
                raise Denied("Invalid username or password.")
            return result
        finally:
            self.login_lock.release()

    def session(self, sid, *, touch=True):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            return self.session_in(db, sid, touch=touch)

    def session_in(self, db, sid, *, touch=True):
        """Revalidate a session inside the transaction that uses its authority."""
        if not isinstance(sid, str) or not SESSION_TOKEN.fullmatch(sid):
            return None
        at = int(self.clock())
        row = db.execute("""SELECT a.id,a.username,a.role,a.active,s.csrf,s.issued,s.touched,
                            f.account_id AS enrolled,v.digest AS verified
                            FROM session s JOIN account a ON a.id=s.account_id
                            LEFT JOIN admin_factor f ON f.account_id=a.id
                            LEFT JOIN verified_session v ON v.digest=s.digest
                            WHERE s.digest=?""", (sha(sid),)).fetchone()
        if row is None:
            return None
        bad_factor = row["role"] == "admin" and (self.require_admin_mfa or row["enrolled"]) and (
            not row["verified"] or not row["enrolled"])
        if self.single_account(db):
            bad_factor = self.reviewer_identity(db) != row["id"]
        if bad_factor or not row["active"] or not 0 <= at-row["issued"] < ABSOLUTE or not 0 <= at-row["touched"] < IDLE:
            db.execute("DELETE FROM session WHERE digest=?", (sha(sid),))
            self.audit(db, "session_expired_or_revoked", row["id"])
            return None
        if touch and at-row["touched"] >= 30:
            db.execute("UPDATE session SET touched=? WHERE digest=?", (at, sha(sid)))
        return {k: row[k] for k in ("id", "username", "role", "csrf")}

    def logout(self, sid, actor):
        with self.db() as db:
            db.execute("DELETE FROM session WHERE digest=?", (sha(sid),))
            self.audit(db, "logout", actor)

    def administer(self, actor, target, action):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            self.require_admin(db, actor)
            if target != actor and target == self.owner_id(db):
                raise Denied("The owner cannot be managed by another administrator.")
            row = db.execute("SELECT id,role,active FROM account WHERE id=?", (target,)).fetchone()
            if not row:
                raise Denied("Unknown account.")
            if action == "deactivate":
                if target == actor or row["role"] == "admin" and db.execute("SELECT count(*) FROM account WHERE role='admin' AND active=1").fetchone()[0] <= 1:
                    raise Denied("The active administrator cannot be deactivated here.")
                db.execute("UPDATE account SET active=0 WHERE id=?", (target,))
            elif action == "activate":
                db.execute("UPDATE account SET active=1 WHERE id=?", (target,))
            elif action != "revoke":
                raise Denied("Unknown administrative action.")
            db.execute("DELETE FROM session WHERE account_id=?", (target,))
            self.audit(db, "account_" + action, actor, target)

    def administrative_view(self, actor):
        with self.db() as db:
            self.require_admin(db, actor)
            return {
                "singleAccount": self.single_account(db),
                "accounts": [dict(row) for row in db.execute("SELECT id,username,role,active,created_at FROM account ORDER BY username")],
                "audit": [dict(row) for row in db.execute("SELECT at,actor,event,target FROM audit ORDER BY id DESC LIMIT 100")],
            }

    def event(self, event, actor=None, target=None):
        with self.db() as db:
            self.audit(db, event, actor, target)
