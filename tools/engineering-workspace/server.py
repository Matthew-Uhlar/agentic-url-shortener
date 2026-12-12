#!/usr/bin/env python3
"""Loopback by default. Hosted requests require a dedicated local TLS proxy."""
import argparse
import base64
import getpass
import hmac
import hashlib
import ipaddress
import socket
import socketserver
import struct
import json
import os
from pathlib import Path
import re
import select
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, quote
import features
from governance import require, reviewer_request
import reviewer_ai
import source_flow

from accounts import Accounts, Denied, SESSION_TOKEN
from engine_bridge import Workspace, Refused, public_trace
from intake import PROFILES
from engineering import Engineering
from candidate import baseline_sha256, DEFAULTS

ROOT = Path(__file__).resolve().parents[2]
UI = Path(__file__).resolve().parent / "ui"
LEGACY = ROOT / "web/src/main/resources/ui"
MAX_FORM = 2_500_000
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
SHORT = re.compile(r"/s/([A-Za-z0-9]{8})")
RUN = re.compile(r"/api/workspace/([0-9a-f-]{36})(?:/(action|patch|export|revise))?")
PUBLIC_ASSETS = {"/login": (UI / "login.html", "text/html"),
                 "/platform.js": (UI / "platform.js", "text/javascript"),
                 "/platform.css": (UI / "platform.css", "text/css")}
LEGACY_ASSETS = {"/" + p: (LEGACY / p, "text/css" if p.endswith(".css") else "text/javascript")
                 for p in ("style.css", "app.js", "tabs.js", "url-list.js", "stream.js", "custom-link.js", "scroll-cue.js")}
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"

# Fixed, reviewer-safe fixtures included in the private package. Neither the path
# nor the digest comes from a browser or a generated proposal.
EXAMPLES = {
    "greenfield": ("greenfield-shortener-core/replay", "T", 5,
        "af107c9590fa1c465ae9fe1b20625f37fff18b1121e11e43bc210e85a2300df5"),
    "brownfield": ("brownfield-click-analytics/replay", "B", 5,
        "5e5237c76cad416c2a8ca6f5554f1e76780fef3e0679c781e09915e046de6c3f"),
    "ambiguous-policy-only": ("ambiguous-safer-links/replay/answers/policy-only", "A", 4,
        "36c20f43404d3bd45bc878e5b77e9755ace8905f0fcb1ef9d5c0c26b71db5f68"),
    "ambiguous-policy-and-expiry": ("ambiguous-safer-links/replay/answers/policy-and-expiry", "A", 5,
        "53affec49833656a77b3d22550de5cddcaf210e3746875a055ec461774040cf8"),
}


def recorded_examples(root):
    out = []
    for key, (relative, prefix, count, pin) in EXAMPLES.items():
        folder = root / "docs/evidence/recorded-runs" / key
        source = root / "scenarios" / relative
        inputs = [folder/"trace.json", folder/"receipt.json"] + [
            source / "tasks" / f"{prefix}{k}.json" for k in range(1, count+1)]
        if key == "brownfield":
            inputs.append(source/"impact-prediction.json")
        if any(f.is_symlink() or not f.is_file() or f.stat().st_size > 2_000_000
               or not f.resolve().is_relative_to(root.resolve()) for f in inputs):
            continue
        blobs = [f.read_bytes().replace(b"\r\n", b"\n") for f in inputs]
        if hashlib.sha256(b"\0".join(blobs)).hexdigest() != pin:
            continue
        trace, receipt, *tasks = map(json.loads, blobs)
        if receipt["patchSha256"] != trace["binding"]["patchSha256"]:
            continue
        example = {"label": key, "source": "Handwritten replay · simulated approvals",
                   "trace": public_trace(trace), "checks": receipt["passedCount"],
                   "moduleTests": receipt["moduleTests"]["run"]}
        if key == "brownfield":
            prediction = tasks.pop()
            example["impact"] = {k: prediction[k] for k in (
                "dataFlowBefore", "dataFlowAfter", "impactedApis", "impactedModules",
                "predictedFilesModified", "predictedNewFiles")}
            example["impact"]["verifiedPaths"] = sorted(receipt["admittedFiles"])
        example["fixtures"] = [{"task": t["taskId"], "diff": t["candidateDiff"]} for t in tasks]
        out.append(example)
    return out


class HttpError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message

def reject(status, message):
    raise HttpError(status, message)

def json_bytes(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()

def unique_pairs(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("Duplicate JSON key")
        out[k] = v
    return out

def create_link(product, state, destination, approved_host, actor, value=""):
    """The same rule interpreter and Java adapter serve live links and disposable probes."""
    if not state.get("program"):
        if value:
            reject(409, "The link rules changed. Refresh this page.")
        return product.call("create", destination, approved_host, actor, state["minutes"], state["capacity"])
    try:
        rule = features.evaluate(state["program"], destination, value, bool(actor),
                                 state["minutes"], state["capacity"])
    except ValueError:
        reject(422, "This input does not meet the active link rules.")
    if not rule["allow"]:
        reject(422, rule["message"] or "Blocked by the active link rules.")
    if rule["code"] and not actor:
        reject(403, "Sign in to choose a short code.")
    result = product.call("create", destination, approved_host, actor, rule["minutes"],
                          rule["capacity"], rule["maxClicks"], str(rule["allowPause"]).lower(), rule["code"])
    if result["status"] == 201 and rule["message"]:
        result["headers"]["Link-Message"] = quote(rule["message"], safe="")
    return result


class Product:
    """Existing Java product classes, accessed only through a private child pipe."""
    def __init__(self, root, authority):
        self.lock = threading.Lock()
        self.temp = tempfile.TemporaryDirectory(prefix="workspace-java-")
        classes = Path(self.temp.name)
        java, javac = shutil.which("java"), shutil.which("javac")
        if not java or not javac:
            raise Denied("JDK 21 or later is required.")
        self.env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}
        subprocess.run([javac, "-encoding", "UTF-8", "--release", "21", "-d", str(classes),
                        *map(str, sorted((root / "engine/src/main/java/demo").glob("*.java"))),
                        str(Path(__file__).with_name("WorkspaceProduct.java"))],
                       check=True, timeout=45, stdin=subprocess.DEVNULL, env=self.env)
        self.proc = subprocess.Popen([java, "-cp", str(classes), "WorkspaceProduct", authority],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     env=self.env, cwd=classes)
        self.buffer = b""

    def close(self):
        with self.lock:
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.wait(timeout=5)
            self.proc.stdin.close()
            self.proc.stdout.close()
            self.temp.cleanup()

    def call(self, operation, *values):
        line = operation.encode("ascii") + b"".join(b"\t" + base64.b64encode(str(v).encode("utf-8")) for v in values) + b"\n"
        if len(line) > 4_000_000:
            reject(413, "Product input exceeds its limit.")
        if not self.lock.acquire(timeout=8):
            reject(503, "Product worker is busy.")
        try:
            if self.proc.poll() is not None:
                reject(503, "Product worker stopped. Restart the local application.")
            # Use nonblocking pipes on both sides; bound the entire exchange.
            deadline = time.monotonic() + 8
            pos = 0
            fd = self.proc.stdin.fileno()
            os.set_blocking(fd, False)
            while pos < len(line):
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([], [fd], [], left)[1]:
                    raise TimeoutError()
                try:
                    pos += os.write(fd, line[pos:pos+65536])
                except BlockingIOError:
                    pass
            fd = self.proc.stdout.fileno()
            while b"\n" not in self.buffer:
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([fd], [], [], left)[0]:
                    raise TimeoutError()
                chunk = os.read(fd, 65536)
                if not chunk or len(self.buffer) + len(chunk) > 8_000_000:
                    raise ValueError("Invalid worker reply")
                self.buffer += chunk
            raw, self.buffer = self.buffer.split(b"\n", 1)
            return json.loads(raw)
        except (OSError, ValueError, TimeoutError):
            if self.proc.poll() is None:
                self.proc.kill()
            reject(503, "Product worker interrupted; restart before continuing.")
        finally:
            self.lock.release()

HOST = "short.example.org"
PUBLIC_DESTINATIONS = frozenset({"example.org", "example.com"})
COOKIE = "__Host-workspace"


def session_marker(sid):
    # A browser tab may hold the marker, never the HTTPS session credential.
    return hashlib.sha256(("tab-v1:" + sid).encode("ascii")).hexdigest()


class Platform(ThreadingHTTPServer):
    hosted = False
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 16

    def __init__(self, root, home, port=0, enable_engine=False, clock=time.time, *, source_desk=False, provider=None,
                 provider_socket=False, provider_link=None, reviewer_ai=False, key_broker_uid=None):
        if source_desk and enable_engine:
            raise Denied("Use a remote source desk or a local engine separately.")
        self.desk = self.desk_listener = None
        self.root = root.resolve(strict=True)
        home = home.expanduser().absolute()
        if home.resolve().is_relative_to(self.root):
            raise Denied("Keep application data outside the checkout.")
        if provider_link is not None:
            if (provider_socket or provider_link.resolve().is_relative_to(self.root)
                    or provider_link.resolve().is_relative_to(home.resolve())):
                raise Denied("Require a separate trusted provider configuration.")
            provider_socket = True
        self.accounts = Accounts(home, clock, require_admin_mfa=self.hosted or provider_socket)
        with self.accounts.db() as db:
            self.single_reviewer = self.accounts.single_account(db)
            if self.single_reviewer:
                self.accounts.reviewer_identity(db)
        if key_broker_uid is not None:
            if (not reviewer_ai or provider is not None or provider_socket
                    or type(key_broker_uid) is not int or key_broker_uid <= 0 or key_broker_uid == os.geteuid()):
                raise Denied("A separate key broker and single reviewer are required.")
            from provider_runtime import Gateway, LocalEndpoint
            provider = Gateway(LocalEndpoint(key_broker_uid, os.geteuid()))
        if reviewer_ai:
            if (key_broker_uid is None and not self.hosted) or not (provider_socket or provider is not None):
                raise Denied("Reviewer inference requires a protected gateway and broker.")
            with self.accounts.db() as db:
                self.accounts.reviewer_identity(db)
        elif self.hosted or provider_socket:
            self.accounts.require_mfa_ready(disconnected=provider is None and not provider_socket)
        elif provider is not None:
            with self.accounts.db() as db:
                if self.accounts.single_account(db):
                    raise Denied("Single-account mode cannot use a provider.")
        if provider_socket and (not self.hosted or provider is not None):
            raise Denied("Provider access requires the private gateway.")
        self.home = self.accounts.root
        import fcntl
        self.application_lock = (self.home / ".platform.lock").open("a")
        try:
            fcntl.flock(self.application_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.application_lock.close()
            raise Denied("Another platform is using this private directory.") from exc
        self.guard = threading.RLock()
        self.workspaces = {}
        self.enable_engine = enable_engine
        self.slots = threading.BoundedSemaphore(12)
        self.engine_slot = threading.Lock()
        self.link_lock = threading.RLock()
        if self.hosted:
            # Sessions are never transferable from another server or transport.
            with self.accounts.db() as db:
                db.execute("DELETE FROM session")
        if provider_socket:
            from provider_runtime import connect
            provider = connect(self.home, link=provider_link)
        self.engineering = Engineering(self.root, self.accounts, provider,
                                       lifecycle=getattr(self, "lifecycle", None), active_demo=self.active_demo, reviewer_ai_enabled=reviewer_ai)
        # Only verified settings can change. The Java worker never loads candidate code.
        self.launch_baseline = baseline_sha256(self.root)
        self.demo_epoch = os.urandom(32).hex()
        with self.accounts.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS replay_archive(
                actor TEXT NOT NULL REFERENCES account(id), submission TEXT NOT NULL,
                PRIMARY KEY(actor, submission))""")
        self.rates = {}
        if self.hosted:
            super().__init__(str(self.proxy_socket), Handler)
            self.authority, self.origin = HOST, "https://" + HOST
        else:
            super().__init__(("127.0.0.1", port), Handler)
            self.authority = "127.0.0.1:" + str(self.server_address[1])
            self.origin = "http://" + self.authority
        try:
            self.product = Product(self.root, self.authority)
            if source_desk:
                from source_desk import Desk, Listener
                self.desk = Desk(self.accounts, lambda: not self.hosted or self.lifecycle.permit(setup=False))
                self.desk_listener = Listener(self.home, self.desk)
        except Exception:
            if hasattr(self, "product"):
                self.product.close()
            self.application_lock.close()
            self.server_close()
            raise

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(8)
        return sock, addr

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        # Never print user-supplied paths, bodies or credentials to logs.
        pass

    def limit(self, key, cap, seconds=60):
        with self.guard:
            now = time.monotonic()
            items = [t for t in self.rates.get(key, []) if now-t < seconds]
            if len(items) >= cap:
                reject(429, "Local request limit reached.")
            items.append(now)
            self.rates[key] = items

    def workspace(self, account):
        with self.guard:
            actor = account["id"]
            if actor not in self.workspaces:
                # Actor is a database-generated UUID, never a path from the browser.
                self.workspaces[actor] = Workspace(self.root, self.home / "runs-by-account" / actor, self.enable_engine)
            return self.workspaces[actor]

    def any_active(self):
        with self.guard:
            return any(w.busy is not None for w in self.workspaces.values())

    @staticmethod
    def archived(db, actor):
        return {r[0] for r in db.execute("SELECT submission FROM replay_archive WHERE actor=?", (actor,))}

    def check_submission(self, actor, key):
        with self.accounts.db() as db:
            if key in self.archived(db, actor):
                reject(404, "Unknown submission.")

    def active_demo(self, db, actor):
        # Only validated, signed-off policy values enter the trusted Java product.
        # No candidate source or generated bytecode is ever loaded by the server.
        event = db.execute("""SELECT id,event,actor,target FROM audit
            WHERE event IN ('policy_activated','policy_restored') ORDER BY id DESC LIMIT 1""").fetchone()
        minutes, capacity = DEFAULTS
        active, program = None, None
        if event and event["event"] == "policy_activated":
            key, revision, digest = event["target"].split("/")
            # Editing the requirement creates a draft. Keep the last successful
            # revision in service until its replacement passes or we restore.
            source = db.execute("""SELECT r.* FROM engineering_revision r JOIN account a ON a.id=r.actor
                WHERE r.id=? AND r.revision=? AND r.actor=? AND a.role='admin'
                AND NOT EXISTS (SELECT 1 FROM engineering_archive WHERE id=r.id)""",
                (key, int(revision), event["actor"])).fetchone()
            if source:
                row = self.engineering.journal._view(db, source, event["actor"])
                if self.approved_policy(row, event["actor"]) and row["evidenceDigest"] == digest:
                    plan = row["evidence"]["proposal"]
                    program = plan.get("program") or row["evidence"].get("inheritedProgram")
                    policy = plan["policy"]
                    minutes, capacity = policy["minutes"], policy["capacity"]
                    if actor == event["actor"]:
                        active = dict(id=key, revision=row["revision"], digest=digest)
        generation = hashlib.sha256(json_bytes([self.demo_epoch, self.launch_baseline, actor,
                                               event["id"] if event else 0, active])).hexdigest()
        return dict(generation=generation, active=active, minutes=minutes, capacity=capacity,
                    program=program, enhanced=bool(program), field=program["field"] if program else "")

    @staticmethod
    def approved_policy(row, actor):
        if (row["actor"] != actor or not row["valid"] or row["rejectedAt"]
                or row["mode"] != "personal" or not row["technicalApproved"]):
            return False
        evidence = row["evidence"]
        check, plan = evidence["verification"], evidence["proposal"]
        if features.depends_on_defaults(evidence.get("inheritedProgram")):
            return False
        required = ["compile", "contract"]
        if reviewer_request(row) or plan.get("program"):
            if reviewer_request(row):
                if not reviewer_ai.eligible(evidence):
                    return False
            elif (evidence.get("usage") is not None or evidence["preview"]["status"] != "rules"
                  or plan["program"] != evidence["preview"]["program"]):
                return False
            required.append("rules")
            if (not plan.get("program") or not check.get("checks")
                    or not all(c["passed"] is True for c in check["checks"])):
                return False
        return (evidence["verified"] is True and check["status"] == "verified"
                and check["passed"] == required
                and check["candidateSha256"] == plan["candidateSha256"] == evidence["candidateSha256"]
                and check["binding"] == plan["binding"])

    def policy(self, actor=None):
        with self.accounts.db() as db:
            db.execute("BEGIN")
            return self.active_demo(db, actor)

    def decide_live(self, sid, data):
        """Commit the human decision and activation together. Never call the provider here."""
        require(set(data) == {"action", "id", "revision", "digest"})
        key, rev = data["id"], data["revision"]
        journal = self.engineering.journal
        with self.link_lock, journal._action(sid, key, rev, "actor") as (db, row):
            actor = row["actor"]
            require(reviewer_request(row) and self.accounts.reviewer_identity(db) == actor)
            require(row["accepted"] and not row["technicalApproved"] and
                    row["evidenceDigest"] == data["digest"] and reviewer_ai.eligible(row["evidence"]))
            target = f'{key}/{rev}/{row["evidenceDigest"]}'
            if data["action"] == "reject-live":
                db.execute("INSERT INTO engineering_rejection VALUES(?,?,?,?,?)",
                           (key, rev, row["evidenceDigest"], "technical", actor))
                self.accounts.audit(db, "engineering_rejected_technical", actor, target)
            else:
                require(data["action"] == "apply-live" and self.engineering.reviewer_ai)
                require(row["evidence"]["generation"] == self.active_demo(db, actor)["generation"])
                if self.hosted:
                    require(self.lifecycle.permit())
                approved = journal._set(db, row, actor, "technical_digest", row["evidenceDigest"])
                require(self.approved_policy(approved, actor))
                self.accounts.audit(db, "reviewer_release_approved", actor, target)
                self.accounts.audit(db, "policy_activated", actor, target)
        return self.engineering.view(sid, key)

    def run_change(self, sid, data):
        # The caller holds engine_slot for the entire command. Never activate a
        # partial run or accept client-supplied settings, patches or test results.
        if data.get("action") in ("apply-live", "reject-live"):
            return self.decide_live(sid, data)
        result = self.engineering.act(sid, data)
        if data["action"] in ("run-live", "repair-live"):
            return result
        if not result["technicalApproved"]:
            return result
        journal = self.engineering.journal
        with self.link_lock, journal._authenticated(sid) as (db, actor):
            if not db.execute("SELECT 1 FROM account WHERE id=? AND role='admin' AND active=1", (actor,)).fetchone():
                reject(403, "Administrator access required.")
            source = journal._current(db, data["id"], data["revision"])
            row = journal._view(db, source, actor)
            if (not self.approved_policy(row, actor) or row["requestDigest"] != data["digest"]
                    or row["evidenceDigest"] != result["evidenceDigest"]):
                reject(409, "Verification changed. The shortener was not updated.")
            self.accounts.audit(db, "policy_activated", actor,
                                f'{row["id"]}/{row["revision"]}/{row["evidenceDigest"]}')
        return result

    def launch_state(self, sid, user, payload):
        # Called under engine_slot, including the final session and token check.
        ws = self.workspace(user)
        if self.launch_baseline != baseline_sha256(self.root):
            reject(409, "Launch files have changed. Restart the Workshop before restoring.")
        journal = self.engineering.journal
        with self.accounts.db() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self.accounts.session_in(db, sid)
            if not current or current["id"] != user["id"]:
                reject(401, "Sign in again.")
            actor = current["id"]
            archived = self.archived(db, actor)
            runs = [r["id"] for r in ws.list(archived, session_marker(sid))]
            proposals = journal.active_personal_in(db, actor)
            # Bind the confirmation to the exact proposal evidence and replay
            # journals, including a decision made in another tab on the same revision.
            events = db.execute("""SELECT max(id) FROM audit WHERE
                (event GLOB 'engineering_*' AND substr(target,1,36) IN
                 (SELECT id FROM engineering_revision WHERE actor=? AND mode='personal'))
                OR (event='workspace_restored' AND actor=?)""", (actor,actor)).fetchone()[0]
            material = [actor, self.launch_baseline, events, proposals, [ws.load(k) for k in runs],
                        self.active_demo(db,actor)["generation"]]
            token = hashlib.sha256(json_bytes(material)).hexdigest()
            result = dict(baseline=self.launch_baseline, proposals=len(proposals), runs=len(runs), token=token)
            if payload is None:
                return result
            if payload != {"token": token}:
                reject(409, "The Workshop changed. Review the latest state before restoring.")
            if current["role"] == "admin":
                if self.product.call("reset-features")["status"] != 200:
                    reject(503, "Product restore unavailable.")
                self.accounts.audit(db, "policy_restored", actor, token)
            journal.archive_personal_in(db, actor)
            db.executemany("INSERT INTO replay_archive VALUES(?,?)", ((actor,k) for k in runs))
            self.accounts.audit(db, "workspace_restored", actor, token)
            return dict(restored=True, proposals=len(proposals), runs=len(runs), baseline=self.launch_baseline)

    def close(self):
        self.server_close()
        if self.desk_listener:
            self.desk_listener.close()
        self.product.close()
        self.application_lock.close()

class HostedPlatform(Platform):
    """Only accept the local TLS terminator on a restricted Unix socket."""
    hosted = True
    address_family = socket.AF_UNIX

    def __init__(self, root, home, proxy_socket, proxy_uid, lifecycle_path, **kwargs):
        sys.path.insert(0, str(ROOT / "tools/hosting"))
        from lifecycle import Lifecycle
        if (not lifecycle_path.is_absolute() or lifecycle_path.resolve().is_relative_to(home.resolve())
                or lifecycle_path.resolve().is_relative_to(ROOT)):
            raise Denied("Separate lifecycle state from application backups and source.")
        self.lifecycle = Lifecycle(lifecycle_path)
        self.proxy_socket = proxy_socket.absolute()
        self.proxy_uid = proxy_uid
        directory = self.proxy_socket.parent
        st = directory.stat()
        if (not hasattr(socket, "SO_PEERCRED") or os.getuid() == 0
                or proxy_uid <= 0 or proxy_uid == os.getuid()
                or directory.resolve(strict=True) != directory
                or st.st_uid != os.getuid() or st.st_mode & 0o027
                or self.proxy_socket.is_symlink() or self.proxy_socket.exists()):
            raise Denied("Require a dedicated proxy UID and a private socket directory.")
        super().__init__(root, home, **kwargs)

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.bound = True
        os.chown(self.proxy_socket, -1, self.proxy_socket.parent.stat().st_gid)
        os.chmod(self.proxy_socket, 0o660)

    def get_request(self):
        sock, _ = super().get_request()
        _, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != self.proxy_uid:
            sock.close()
            raise PermissionError("Untrusted proxy identity")
        return sock, ("proxy", 0)

    def server_close(self):
        super().server_close()
        if getattr(self, "bound", False):
            self.bound = False
            self.proxy_socket.unlink(missing_ok=True)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "LocalEngineeringWorkspace"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        self.dispatch("GET")

    def do_HEAD(self):
        self.dispatch("HEAD")

    def do_POST(self):
        self.dispatch("POST")

    def do_OPTIONS(self):
        self.dispatch("OPTIONS")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def do_PATCH(self):
        self.dispatch("PATCH")

    def single(self, name, required=False):
        vals = self.headers.get_all(name, [])
        if len(vals) > 1 or required and len(vals) != 1:
            reject(400, "Invalid request headers.")
        return vals[0] if vals else None

    def send(self, status, body=b"", content_type="text/plain; charset=utf-8", headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if self.server.hosted:
            self.send_header("Strict-Transport-Security", "max-age=31536000")
            self.send_header("X-Robots-Tag", "noindex, nofollow")
            if status == 200 and hasattr(self, "session_cookie"):
                self.send_header("Set-Cookie", COOKIE + "=" + self.session_cookie +
                                 "; Path=/; HttpOnly; Secure; SameSite=Strict" +
                                 ("" if self.session_cookie else "; Max-Age=0"))
        self.send_header("Connection", "close")
        for key, value in (headers or {}).items():
            if key not in ("Location", "ETag", "Link-Expires-At", "Link-Message", "Content-Disposition") or not isinstance(value, str) or any(ord(c)<32 or ord(c)>126 for c in value):
                continue
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)
        self.close_connection = True

    def js(self, status, value, headers=None):
        self.send(status, json_bytes(value), "application/json; charset=utf-8", headers)

    def asset(self, path, content_type):
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1_000_000:
            reject(404, "Resource unavailable.")
        body = path.read_bytes()
        if path == UI / "login.html" and self.server.single_reviewer:
            body = re.sub(rb"<!-- legacy-factor -->.*?<!-- /legacy-factor -->", b"", body, flags=re.S)
        self.send(200, body, content_type + "; charset=utf-8")

    def method(self, actual, allowed):
        if actual not in allowed:
            reject(405, "Method not allowed.")

    def body(self, cap, media):
        if self.single("Transfer-Encoding") is not None:
            reject(400, "Transfer encoding is not supported.")
        length = self.single("Content-Length", True)
        if not length or not re.fullmatch(r"[0-9]{1,8}", length):
            reject(400, "Invalid content length.")
        if int(length) > cap:
            reject(413, "Request exceeds its size limit.")
        content_type = self.single("Content-Type", True)
        if content_type.lower() not in (media, media+"; charset=utf-8", media+";charset=utf-8"):
            reject(415, "Unsupported content type.")
        data = self.rfile.read(int(length))
        if len(data) != int(length):
            reject(400, "Incomplete request.")
        try:
            return data.decode("utf-8", errors="strict")
        except UnicodeError:
            reject(400, "Invalid UTF-8.")

    def payload(self, cap=16000):
        try:
            data = json.loads(self.body(cap, "application/json"), object_pairs_hook=unique_pairs,
                              parse_constant=lambda x: (_ for _ in ()).throw(ValueError("Nonfinite")))
        except (ValueError, RecursionError):
            reject(400, "Invalid JSON.")
        if not isinstance(data, dict):
            reject(400, "Supply a JSON object.")
        return data

    def form(self, keys, cap=20000, repeated=False):
        try:
            raw = self.body(cap, "application/x-www-form-urlencoded")
            if re.search(r"%(?![0-9a-fA-F]{2})", raw):
                raise ValueError()
            pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=1100, encoding="utf-8", errors="strict")
            if any(k not in keys for k,v in pairs):
                raise ValueError()
            if repeated:
                return pairs
            values = unique_pairs(pairs)
            if set(values) != set(keys):
                raise ValueError()
            return values
        except (ValueError, UnicodeError):
            reject(400, "Invalid form fields.")

    def sid(self):
        authorization = self.single("Authorization")
        if self.server.hosted:
            if authorization is not None:
                reject(403, "Use a secure browser session.")
            values = [v.strip()[len(COOKIE)+1:] for v in (self.single("Cookie") or "").split(";")
                      if v.strip().startswith(COOKIE + "=")]
            if len(values) != 1 or not SESSION_TOKEN.fullmatch(values[0]):
                return None
            marker = self.single("X-Workspace-Session")
            if not marker or not hmac.compare_digest(marker, session_marker(values[0])):
                return None
            return values[0]
        if authorization is None or not authorization.startswith("Bearer "):
            return None
        sid = authorization.removeprefix("Bearer ")
        return sid if SESSION_TOKEN.fullmatch(sid) else None

    def authenticate(self, method, admin=False, *, touch=True):
        user = self.server.accounts.session(self.sid(), touch=touch)
        if not user:
            reject(401, "Authentication required.")
        if admin and user["role"] != "admin":
            self.server.accounts.event("authorization_denied", user["id"])
            reject(403, "Administrator authorization required.")
        if method == "POST":
            csrf = self.single("X-CSRF-Token")
            if not csrf or not hmac.compare_digest(csrf, user["csrf"]):
                self.server.accounts.event("csrf_denied", user["id"])
                reject(403, "Invalid request authorization.")
        return user

    def product(self, operation, *args):
        # UrlStream represents links inside the private pipe using http.
        # Convert only our exact public short links, never external input.
        hosted = self.server.hosted and operation in ("check", "stream")
        if hosted:
            args = list(args)
            for i in ([1] if operation == "check" else range(4, 4 + args[1])):
                value = args[i]
                if SHORT.fullmatch(value.removeprefix("http://" + HOST)) and value.startswith("http://" + HOST):
                    reject(422, "Short links require HTTPS.")
                if value.startswith(self.server.origin) and SHORT.fullmatch(value[len(self.server.origin):]):
                    args[i] = "http://" + value[8:]
        value = self.server.product.call(operation, *args)
        if hosted and operation == "stream" and value["status"] == 200:
            report = json.loads(value["body"])
            for row in report["results"] + report.get("links", []):
                if "redirectStatus" in row and row["input"].startswith("http://" + HOST + "/s/"):
                    row["input"] = "https://" + row["input"][7:]
            value["body"] = json_bytes(report)
        self.send(value["status"], value["body"], value["type"], value["headers"])

    def dispatch(self, method):
        try:
            if self.single("Host", True) != self.server.authority:
                reject(403, "Use the local address printed by the launcher.")
            self.server.limit("global-requests", 900)
            if self.server.hosted:
                if self.single("X-Forwarded-Proto", True) != "https":
                    reject(403, "HTTPS required.")
                ip = ipaddress.ip_address(self.single("X-Real-IP", True))
                # Staging is reachable only by a host-local readiness probe.
                # Keep the authenticated owner stop path open after a freeze.
                emergency = method == "POST" and self.path == "/api/admin/provider"
                if not emergency and not self.server.lifecycle.permit(setup=ip.is_loopback):
                    reject(503, "Reviewer access is closed.")
                # Bound the number of buckets, including under address rotation.
                bucket = hashlib.sha256(ip.packed).digest()[:2].hex()
                self.client_bucket = bucket
                self.server.limit("remote-" + bucket, 180)
                if self.path == "/api/links":
                    self.server.limit("create-" + bucket, 6)
                if self.path == "/api/login":
                    self.server.limit("signin-" + bucket, 10)
            elif self.client_address[0] != "127.0.0.1":
                reject(403, "Loopback only.")
            if self.single("Transfer-Encoding") is not None:
                reject(400, "Transfer encoding is not supported.")
            if method == "POST" and self.single("Origin", True) != self.server.origin:
                reject(403, "Requests must originate from this local application.")
            # BaseHTTPRequestHandler normalizes a leading //; reject the original target too.
            words = self.requestline.split()
            if len(words) < 2 or words[1] != self.path:
                reject(404, "Unknown route.")
            if not self.path.startswith("/") or self.path.startswith("//") or "?" in self.path or "#" in self.path or "%" in self.path or "\\" in self.path:
                reject(404, "Unknown route.")
            self.route(method, self.path)
        except HttpError as e:
            self.js(e.status, {"error": e.message, "reason": e.message})
        except (Denied, Refused, ValueError, KeyError, TypeError, UnicodeError):
            self.js(400, {"error": "Request refused.", "reason": "Invalid or unauthorized operation."})
        except (OSError, RuntimeError, subprocess.SubprocessError, sqlite3.Error):
            try:
                self.js(503, {"error": "Local service unavailable."})
            except OSError:
                pass

    def route(self, method, path):
        if self.server.hosted and path == "/robots.txt":
            self.method(method, ("GET", "HEAD"))
            return self.send(200, "User-agent: *\nDisallow: /\n")
        if path == "/":
            self.method(method, ("GET", "HEAD"))
            if self.server.hosted:
                return self.asset(UI / "hosted.html", "text/html")
            return self.asset(UI / "home.html", "text/html")
        if path in PUBLIC_ASSETS:
            self.method(method, ("GET", "HEAD"))
            return self.asset(*PUBLIC_ASSETS[path])
        short = SHORT.fullmatch(path)
        if short:
            self.method(method, ("GET", "HEAD"))
            self.server.limit("redirect", 300)
            return self.product("resolve", short.group(1), method)
        if path == "/api/links":
            self.method(method, ("POST",))
            self.server.limit("create", 30)
            d = unique_pairs(self.form(("destination", "approvedHost", "value"), repeated=True))
            if not {"destination", "approvedHost"} <= d.keys() or len(d.get("value", "")) > 256:
                reject(400, "Invalid shortener input.")
            if len(d["destination"])>2048 or len(d["approvedHost"])>253:
                reject(422,"Destination or host exceeds its limit.")
            if self.server.hosted and d["approvedHost"] not in PUBLIC_DESTINATIONS:
                reject(422, "Use example.org or example.com in this public demonstration.")
            actor = ""
            if any(self.single(k) is not None for k in ("Authorization", "X-Workspace-Session", "X-CSRF-Token")):
                actor = self.authenticate(method)["id"]
            with self.server.link_lock:
                state = self.server.policy()
                result = create_link(self.server.product, state, d["destination"],
                                     d["approvedHost"], actor, d.get("value", ""))
            return self.send(result["status"], result["body"], result["type"], result["headers"])
        if path == "/api/links/policy":
            self.method(method, ("GET",))
            state = self.server.policy()
            return self.js(200, {k: state[k] for k in ("minutes", "capacity", "enhanced", "field")})
        if path in ("/api/links/mine", "/api/links/manage"):
            listing = path.endswith("/mine")
            self.method(method, ("GET",) if listing else ("POST",))
            actor = self.authenticate(method)["id"]
            self.server.limit("manage-" + actor, 60)
            if listing:
                return self.product("mine", actor)
            data = self.payload(256)
            if (set(data) != {"code", "action"} or data["action"] not in ("pause", "resume")
                    or type(data["code"]) is not str or not re.fullmatch("[a-zA-Z0-9]{8}", data["code"])):
                reject(400, "Invalid link action.")
            with self.server.link_lock:
                return self.product("manage", actor, data["code"], data["action"])
        if path in ("/api/links/stats", "/api/rules/history"):
            self.method(method, ("GET",))
            actor = self.authenticate(method)["id"]
            self.server.limit("activity-" + actor, 60)
            return self.product("stats" if path == "/api/links/stats" else "history", actor)
        if path == "/api/login":
            self.method(method, ("POST",))
            d = self.payload(4096)
            if set(d) not in ({"username", "password"}, {"username", "password", "otp"}):
                reject(400, "Invalid sign-in request.")
            try:
                sid, user = self.server.accounts.login(d["username"], d["password"], self.sid(),
                    otp=d.get("otp"), client=self.client_bucket if self.server.hosted else None)
            except Denied:
                reject(401, "Invalid credentials or sign-in temporarily unavailable.")
            if self.server.hosted:
                self.session_cookie = sid
                return self.js(200, {**user, "marker": session_marker(sid)})
            return self.js(200, {**user, "token": sid})
        if path == "/api/session":
            self.method(method, ("GET",))
            user = self.server.accounts.session(self.sid())
            return self.js(200, {"account": user})
        if path == "/api/logout":
            self.method(method, ("POST",))
            user = self.authenticate(method)
            if self.payload() != {}:
                reject(400, "Unexpected sign-out fields.")
            self.server.accounts.logout(self.sid(), user["id"])
            if self.server.hosted:
                self.session_cookie = ""
            return self.js(200, {"signedOut": True})
        if path in ("/workspace", "/history", "/rules", "/admin"):
            self.method(method, ("GET", "HEAD"))
            if path == "/rules":
                page = (LEGACY / "index.html").read_text()
                page = page.replace('<script src="/tabs.js"', '<script src="/platform.js" defer></script><script src="/tabs.js"',1)
                page = page.replace('<main class="wrap">', '<main class="wrap"><nav id="platform-nav" aria-label="Application areas"></nav>',1)
            else:
                page = (UI / ("admin.html" if path == "/admin" else "workspace.html")).read_text(encoding="utf-8")
            # Navigation loads a static shell. The browser proves its origin-scoped session
            # through the API before revealing the workspace or requesting any private data.
            page = page.replace("<main ", "<main hidden ", 1)
            return self.send(200, page, "text/html; charset=utf-8")
        if path in LEGACY_ASSETS:
            self.method(method, ("GET", "HEAD"))
            return self.asset(*LEGACY_ASSETS[path])
        if path in ("/api/state", "/api/run", "/api/check-link", "/api/stream"):
            user = self.authenticate(method)
            self.server.limit("rules-"+user["id"], 60)
            if path == "/api/state":
                self.method(method, ("GET",))
                return self.product("state", user["id"])
            self.method(method, ("POST",))
            if path == "/api/run":
                d = self.form(("cutoff", "boundary", "host"), 512)
                return self.product("run", user["id"], self.single("If-Match",True), d["cutoff"], d["boundary"], d["host"])
            if path == "/api/check-link":
                d = self.form(("code", "destination", "host"))
                return self.product("check", d["code"], d["destination"], d["host"])
            pairs = self.form(("url","expected","host","link"), MAX_FORM, True)
            grouped = {k: [v for a,v in pairs if a==k] for k in ("host","url","expected","link")}
            if len(grouped["host"]) != 1:
                reject(400, "Supply one host policy.")
            a,b,c = grouped["url"],grouped["expected"],grouped["link"]
            return self.product("stream", grouped["host"][0], len(a),len(b),len(c),*a,*b,*c)
        if path == "/api/admin/provider":
            self.method(method, ("GET", "POST"))
            user = self.authenticate(method, admin=True)
            service = self.server.engineering
            if service.reviewer_ai:
                with service.journal._authenticated(self.sid()) as (db, actor):
                    if actor != self.server.accounts.reviewer_identity(db):
                        reject(403, "Reviewer authority required.")
            elif not service.journal.is_owner(self.sid()):
                reject(403, "Initial owner required.")
            if service.provider is None:
                if method == "POST":
                    reject(409, "No trusted provider configured.")
                return self.js(200, {"configured": False})
            ledger = service.provider.ledger
            if method == "POST":
                if self.payload() != {"action": "stop"}:
                    reject(400, "Only emergency shutdown is available here.")
                # Do not queue behind an exchange. Shutdown races with claim
                # in the ledger itself. No browser action may create credits.
                try:
                    ledger.enable(False)
                except Exception:
                    reject(503, "Provider stop unconfirmed. Check the private service.")
                self.server.accounts.event("provider_disabled", user["id"])
            try:
                report = ledger.report()
            except Exception:
                reject(503, "Provider status unavailable.")
            return self.js(200, {"configured": True, "budget": report})
        if path == "/api/admin":
            self.method(method, ("GET", "POST"))
            user = self.authenticate(method, admin=True)
            if method == "GET":
                return self.js(200, self.server.accounts.administrative_view(user["id"]))
            d = self.payload(4096)
            if set(d)=={"username","password","role"}:
                self.server.accounts.create(d["username"],d["password"],d["role"],user["id"])
            elif set(d)=={"target","action"} and isinstance(d["target"],str) and UUID.fullmatch(d["target"]):
                self.server.accounts.administer(user["id"],d["target"],d["action"])
            else:
                reject(400, "Invalid administrative operation.")
            return self.js(200, self.server.accounts.administrative_view(user["id"]))
        if path == "/api/proposals" or path.startswith("/api/proposals/"):
            user = self.authenticate(method)
            service = self.server.engineering
            self.server.limit("proposal-" + user["id"], 60)
            if path != "/api/proposals":
                self.method(method, ("GET",))
                key = path.removeprefix("/api/proposals/")
                if not UUID.fullmatch(key):
                    reject(404, "Unknown proposal.")
                return self.js(200, service.view(self.sid(), key))
            self.method(method, ("GET", "POST"))
            if method == "GET":
                with self.server.accounts.db() as db:
                    single = self.server.accounts.single_account(db)
                state = self.server.policy(user["id"])
                state.pop("program")
                return self.js(200, {"proposals": service.journal.list(self.sid()),
                                     "singleAccount": single, "reviewerAI": service.reviewer_ai,
                                     "providerConfigured": service.provider is not None,
                                     "policy": state})
            data = self.payload()
            self.server.limit("decision-" + user["id"], 30)
            # Serialize revisions with admission. Account revocations committed
            # before authorization win. Ledger shutdown still fences later claims.
            if not self.server.engine_slot.acquire(blocking=False):
                reject(409, "A workspace command is active.")
            try:
                if self.server.any_active():
                    reject(409, "An isolated worker command is active.")
                if data.get("action") in ("run", "run-live", "repair-live", "apply-live", "reject-live"):
                    self.authenticate(method, admin=True)
                    try:
                        result = self.server.run_change(self.sid(), data)
                    except RuntimeError:
                        if data["action"] == "run-live":
                            reject(503, "Request unconfirmed. Check usage before submitting another request.")
                        raise
                else:
                    result = service.act(self.sid(), data)
            finally:
                self.server.engine_slot.release()
            return self.js(200, result)
        if path == "/api/examples":
            self.method(method, ("GET",))
            self.authenticate(method)
            return self.js(200, {"examples": [{"profile":k,"requirement":v[0],"context":v[1],"clarity":v[2]} for k,v in PROFILES.items()]})
        if path == "/api/evidence/source":
            self.method(method, ("GET",))
            self.authenticate(method)
            def published(name, expected):
                p = self.server.root / "docs/evidence/publication" / name
                if p.is_symlink() or not p.is_file() or p.stat().st_size > 96000:
                    reject(404, "No recorded source workflows.")
                raw = p.read_bytes().replace(b"\r\n", b"\n")
                if hashlib.sha256(raw).hexdigest() != expected:
                    reject(409, "The recorded source evidence has changed.")
                return json.loads(raw)

            previous = published("source-workflow.json", "a64a3cb29d3b41e92a71f395a1c9d9d33854e6f1237b30ae7e0eb903dbd86598")
            current = published("source-proof.json", "8d866da631a60fddb962d0545d15dd46e96514d2f1c5295f4a9a3f8e2a9f88e9")
            return self.js(200, [current, *previous])
        if path == "/api/evidence/replan":
            self.method(method, ("GET",))
            self.authenticate(method)
            p = self.server.root / "docs/evidence/publication/replan-observed.json"
            if p.is_symlink() or not p.is_file() or p.stat().st_size > 4096:
                reject(404, "No verified scope change record.")
            raw = p.read_bytes().replace(b"\r\n", b"\n")
            if hashlib.sha256(raw).hexdigest() != "218d188bc17fc5940482a98a64c6132f1f64a3427db9a1db90859852b2f28794":
                reject(409, "The scope change record has changed.")
            return self.js(200, json.loads(raw))
        if path == "/api/evidence":
            self.method(method, ("GET",))
            self.authenticate(method)
            self.server.limit("examples", 30)
            return self.js(200, {"runs": recorded_examples(self.server.root)})
        if path == "/api/launch-state":
            self.method(method, ("GET", "POST"))
            user = self.authenticate(method)
            self.server.limit("restore-"+user["id"], 30)
            payload = self.payload(256) if method == "POST" else None
            if not self.server.engine_slot.acquire(blocking=False):
                reject(409, "Wait for the active Workshop command to finish.")
            try:
                if self.server.any_active():
                    reject(409, "Wait for the active worker to finish.")
                with self.server.link_lock:
                    result = self.server.launch_state(self.sid(), user, payload)
            finally:
                self.server.engine_slot.release()
            return self.js(200, result)
        if path == "/api/desk":
            self.method(method, ("POST",))
            user = self.authenticate(method, admin=True, touch=False)
            if not self.server.desk:
                reject(404, "Source desk is disabled.")
            self.server.limit("desk-" + user["id"], 50)
            data = self.payload(24000)
            if data.get("action") != "status":
                self.authenticate(method, admin=True)
            try:
                result = self.server.desk.browser(self.sid(), user["id"], data)
            except source_flow.SourceError as exc:
                reject(409, str(exc))
            if data["action"] != "status":
                self.server.accounts.event("desk_" + data["action"], user["id"], result["id"])
            return self.js(200, result)
        if path == "/api/source":
            self.method(method, ("POST",))
            user = self.authenticate(method, admin=True)
            self.server.limit("source-" + user["id"], 30)
            data = self.payload()
            ws = self.server.workspace(user)
            if not self.server.engine_slot.acquire(blocking=False):
                reject(409, "A worker operation is active. Retry after it finishes.")
            try:
                if data.get("action") not in ("read", "capabilities") and self.server.any_active():
                    reject(409, "Wait until the worker reaches a gate.")
                with self.server.accounts.db() as db:
                    archived = self.server.archived(db, user["id"])
                try:
                    result = source_flow.handle(ws, data, archived, lambda: self.authenticate(method, admin=True),
                                                session_marker(self.sid()))
                except source_flow.SourceError as exc:
                    reject(422, str(exc))
                if data.get("action") == "capabilities" and self.server.desk:
                    result["desk"] = True
                if data.get("action") not in ("read", "capabilities"):
                    self.server.accounts.event("source_" + data["action"], user["id"], result["id"])
                return self.js(200, result)
            finally:
                self.server.engine_slot.release()
        if path == "/api/workspace":
            user = self.authenticate(method)
            self.method(method, ("GET","POST"))
            self.server.limit("workspace-intake-"+user["id"], 30)
            ws = self.server.workspace(user)
            if method == "GET":
                with self.server.accounts.db() as db:
                    archived = self.server.archived(db, user["id"])
                visible = ws.list(archived, session_marker(self.sid()))
                return self.js(200, {"submissions":visible,"engineAvailable":ws.enabled})
            data = self.payload()
            with self.server.engine_slot:
                # The scoped account and its private directory are the only source of run ownership.
                if self.server.any_active():
                    reject(409, "An isolated worker command is active.")
                with self.server.accounts.db() as db:
                    archived = self.server.archived(db, user["id"])
                result = ws.submit(data, archived=archived)
            self.server.accounts.event("workspace_submitted",user["id"],result["id"])
            return self.js(201,result)
        match = RUN.fullmatch(path)
        if match:
            user = self.authenticate(method)
            self.server.limit("workspace-"+user["id"], 60)
            key, action = match.groups()
            if not UUID.fullmatch(key):
                reject(404,"Unknown submission.")
            ws = self.server.workspace(user)
            self.server.check_submission(user["id"], key)
            try:
                record = ws.load(key)
                if "sourceSession" in record and record["sourceSession"] != session_marker(self.sid()):
                    raise Refused("Unknown submission.")
            except Refused:
                self.server.accounts.event("run_access_denied",user["id"])
                reject(404,"Unknown submission.")
            if action == "revise":
                self.method(method, ("POST",))
                values = self.payload()
                with self.server.engine_slot:
                    if self.server.any_active():
                        reject(409,"An isolated worker command is active.")
                    self.server.check_submission(user["id"], key)
                    with self.server.accounts.db() as db:
                        archived = self.server.archived(db, user["id"])
                    result = ws.submit(values,parent=key,archived=archived)
                self.server.accounts.event("workspace_revised",user["id"],result["id"])
                return self.js(201,result)
            if action == "action":
                self.method(method, ("POST",))
                data = self.payload()
                if set(data)!={"command","values"} or not isinstance(data["values"],dict) or not isinstance(data["command"],str):
                    reject(400,"Invalid action.")
                with self.server.engine_slot:
                    if data["command"]!="stop" and self.server.any_active():
                        reject(409,"An isolated worker command is active.")
                    self.server.check_submission(user["id"], key)
                    if ws.load(key)["intake"]["mode"] == "source":
                        self.authenticate(method, admin=True)
                    result = ws.action(key,data["command"],data["values"])
                try:
                    self.server.accounts.event("workspace_action",user["id"],key)
                    result["accountAuditRecorded"] = True
                except (sqlite3.Error, OSError):
                    result["accountAuditRecorded"] = False
                return self.js(200,result)
            self.method(method, ("GET",))
            if action == "patch":
                return self.send(200,ws.patch(key))
            if action == "export":
                return self.js(200,ws.view(key,export=True),{"Content-Disposition":"attachment; filename=engineering-evidence.json"})
            return self.js(200,ws.view(key))
        reject(404,"Unknown route.")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init","serve"))
    parser.add_argument("--home", type=Path, default=Path.home()/".agentic-workspace")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--enable-engine", action="store_true")
    parser.add_argument("--source-desk", action="store_true",
                        help="Allow one private operator connection for isolated source review.")
    parser.add_argument("--single-account", action="store_true",
                        help="Initialize one password-only reviewer administrator.")
    parser.add_argument("--proxy-socket", type=Path)
    parser.add_argument("--proxy-uid", type=int)
    parser.add_argument("--lifecycle", type=Path)
    parser.add_argument("--reviewer-anthropic", action="store_true",
                        help="Use the single reviewer administrator with a protected broker.")
    provider = parser.add_mutually_exclusive_group()
    provider.add_argument("--key-broker-uid", type=int, help="Dedicated local reviewer broker UID.")
    provider.add_argument("--provider-socket", action="store_true")
    provider.add_argument("--provider-link", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if args.home.resolve().is_relative_to(ROOT):
        parser.error("Use a private directory outside the source checkout.")
    if args.source_desk and (args.command != "serve" or args.enable_engine):
        parser.error("Use the source desk on a gateway without a local engine.")
    if args.key_broker_uid is not None and not args.reviewer_anthropic:
        parser.error("Enable reviewer Anthropic for the dedicated key broker.")
    if args.reviewer_anthropic and (args.command != "serve" or
            (args.key_broker_uid is None and not (args.proxy_socket and (args.provider_socket or args.provider_link)))):
        parser.error("Reviewer Anthropic requires a private broker.")
    if args.single_account and args.command != "init":
        parser.error("Choose single-account operation at initialization.")
    if args.command=="init":
        accounts=Accounts(args.home)
        username=input("Administrator username: ").strip()
        first=getpass.getpass("Administrator password (12+ characters): ")
        if first!=getpass.getpass("Confirm password: "):
            parser.error("Passwords do not match.")
        accounts.create(username,first,"admin",initial=True,single_account=args.single_account)
        print("Administrator provisioned. Password not stored in plaintext.")
        return
    if args.proxy_socket:
        if not args.proxy_uid or not args.lifecycle or args.enable_engine:
            parser.error("Require dedicated proxy UID and lifecycle path. Keep the replay worker private.")
        server = HostedPlatform(ROOT, args.home, args.proxy_socket, args.proxy_uid, args.lifecycle,
                                source_desk=args.source_desk,
                                provider_socket=args.provider_socket, provider_link=args.provider_link,
                                reviewer_ai=args.reviewer_anthropic, key_broker_uid=args.key_broker_uid)
    else:
        if args.proxy_uid is not None or args.provider_socket or args.provider_link or args.lifecycle:
            parser.error("Proxy settings require a private socket.")
        server=Platform(ROOT,args.home,args.port,args.enable_engine,source_desk=args.source_desk,
                        reviewer_ai=args.reviewer_anthropic, key_broker_uid=args.key_broker_uid)
    try:
        if server.accounts.count()==0:
            parser.error("Provision an administrator with the init command first.")
        print("Open "+server.origin+"/",flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.close()

if __name__=="__main__":
    main()
