"""Single-use operator channel for an authenticated source review.

The HTTP side can enqueue only typed decisions. A local Unix peer initiates the
connection. The gateway has no model, signer, worker credentials or shell here.
"""
import json
import os
from pathlib import Path
import re
import socket
import socketserver
import stat
import struct
import threading
import time
import uuid

import source_flow as flow
import source_review

PUBLIC_KEY = re.compile(r"[0-9a-f]{64}")
LABEL_REQUEST = "Let creators attach a short label to a link."
TERMINAL = {"failed", "stopped", "rejected", "promoted", "needs-contract"}
LIMIT = 1_200_000


def read_message(stream):
    line = stream.readline(LIMIT + 1)
    flow.check(line.endswith(b"\n") and len(line) <= LIMIT)
    value = json.loads(line, object_pairs_hook=flow.unique)
    flow.check(isinstance(value, dict))
    return value


class Desk:
    def __init__(self, accounts, permitted):
        self.accounts = accounts
        self.permitted = permitted
        self.lock = threading.Lock()
        self.job = {"state": "offline", "id": None, "revision": 0}
        self.attached = False
        self.sid = self.actor = self.pending = self.started = None
        self.expected = []
        self.seen = self.decision = None

    def advance(self, state, **values):
        self.job = dict(self.job, state=state, revision=self.job["revision"] + 1, **values)
        self.job["canRevise"] = (self.job.get("method") == "operator" and self.job.get("iteration") == 1
                                 and state in ("owner-review", "approved")
                                 and len(self.job["record"]["calls"]) <= 24)
        if state in TERMINAL:
            self.pending = None

    def attach(self, hello):
        with self.lock:
            flow.check(not self.attached and set(hello) == {"method", "technicalKey"})
            flow.check(hello["method"] in ("operator", "recorded") and PUBLIC_KEY.fullmatch(hello["technicalKey"]))
            self.job = {**hello, "state": "ready", "id": str(uuid.uuid4()), "revision": 1,
                        "iteration": 1, "history": [], "canRevise": False}
            self.sid = self.actor = self.pending = self.seen = None
            self.expected = []
            self.decision = None
            self.started = time.monotonic()
            self.attached = True
            return {"id": self.job["id"]}

    def detach(self):
        with self.lock:
            self.attached = False
            if not self.actor:
                self.job = {"state": "offline", "id": None, "revision": 0}
            elif self.job["state"] not in TERMINAL:
                self.advance("failed")

    def expire(self):
        if self.started and time.monotonic() - self.started > 3600 and self.job["state"] not in TERMINAL:
            self.advance("stopped")

    def browser(self, sid, actor, data):
        with self.lock:
            self.expire()
            d = self.job
            state, action = d["state"], data.get("action")
            if self.actor and (self.actor != actor or self.sid != sid):
                flow.check(data == {"action": "status"})
                return {"state": "occupied" if self.attached else "offline", "id": None, "revision": 0}
            if data == {"action": "status"}:
                return d
            flow.check(self.attached and state not in TERMINAL and type(data.get("revision")) is int
                       and data["revision"] == d["revision"] and data.get("id") == d["id"],
                       "This review changed. Check the latest result.")
            fields = set(data) - {"action", "id", "revision"}
            if action == "start":
                flow.check(state == "ready" and fields == {"request", "ownerKey", "technicalKey", "profile"})
                flow.check(d["technicalKey"] == data["technicalKey"] and PUBLIC_KEY.fullmatch(data["ownerKey"])
                           and data["ownerKey"] != d["technicalKey"])
                request = flow.text(data["request"], 2000)
                profile = data["profile"]
                flow.check(profile in ("labeled-links", "source-change"))
                if flow.PASSWORD.search(request):
                    flow.check(profile == "source-change")
                    profile = "protected-links"
                if d["method"] == "recorded":
                    flow.check(request == LABEL_REQUEST and profile == "labeled-links",
                               "The rehearsal accepts only the displayed label example.")
                self.actor, self.sid = actor, sid
                self.pending = dict(action=action, request=request, profile=profile, ownerKey=data["ownerKey"])
                self.advance("interpreting", request=request, profile=profile, ownerKey=data["ownerKey"])
            elif action == "revise":
                flow.check(d["canRevise"] and fields == {"request", "profile", "evidence"})
                prior = flow.previous_scope(d["record"])
                request = flow.text(data["request"], 2000)
                profile = data["profile"]
                flow.check(request != d["request"] and data["evidence"] == prior["evidenceSha256"]
                           and profile in ("source-change", "labeled-links"))
                if flow.PASSWORD.search(request):
                    flow.check(profile == "source-change")
                    profile = "protected-links"
                self.pending = dict(action=action, request=request, profile=profile, evidence=data["evidence"])
                self.advance("superseding", replacement=request, replacementProfile=profile)
            elif action == "answer":
                flow.check(state == "clarifying" and fields == {"answers"})
                questions = d["brief"]["questions"]
                answers = flow.strings(data["answers"], len(questions), len(questions))
                flow.check("suggested" not in d or answers == d["suggested"],
                           "The rehearsal requires the recorded answers. Fresh answers need a live operator.")
                for q, a in zip(questions, answers):
                    flow.check(not q["choices"] or a in q["choices"])
                prior_answers = sum(item["answers"] for item in d["history"])
                flow.check(prior_answers + len(self.expected) + len(answers) <= 24)
                self.expected += [{"question": q["question"], "answer": a} for q, a in zip(questions, answers)]
                self.pending = dict(action=action, answers=answers)
                self.advance("interpreting")
            elif action == "confirm":
                flow.check(state == "awaiting-confirmation" and fields == {"digest"} and data["digest"] == d["digest"])
                self.pending = dict(action=action, digest=d["digest"])
                self.advance("generating")
            elif action in ("decide", "promote"):
                decide = action == "decide"
                flow.check(state == ("owner-review" if decide else "approved"))
                flow.check(fields == ({"evidence", "signature", "decision"} if decide else {"evidence"}))
                flow.check(data["evidence"] == d["record"]["trace"]["binding"]["evidenceSha256"])
                command = {"action": action, "evidence": data["evidence"]}
                if decide:
                    flow.check(data["decision"] in ("approve", "reject")
                               and re.fullmatch("[A-Za-z0-9+/]{86}==", data["signature"]))
                    self.decision = data["decision"]
                    command.update(decision=data["decision"], signature=data["signature"])
                self.pending = command
                self.advance("deciding" if decide else "promoting")
            elif action == "stop":
                flow.check(not fields and self.actor and state != "promoting")
                self.advance("stopped")
            else:
                raise flow.SourceError("Unsupported source review action.")
            return self.job

    def operator(self, data):
        """Consume each browser instruction at most once. Never return account or session data."""
        with self.lock:
            self.expire()
            d = self.job
            if d["state"] in TERMINAL:
                return {"closed": True}
            event = data["event"]
            flow.check(data["id"] == d["id"])
            if self.actor:
                user = self.accounts.session(self.sid, touch=False)
                if not user or user["role"] != "admin" or user["id"] != self.actor or not self.permitted():
                    self.advance("stopped")
                    return {"closed": True}
            if event == "next":
                if self.pending is None:
                    return {"wait": True}
                command, self.pending = self.pending, None
                return dict(command, revision=d["revision"])
            flow.check(self.pending is None and data["revision"] == d["revision"] and self.actor)
            if event == "check":
                return {"revision": d["revision"]}
            if event == "superseded":
                flow.check(d["state"] == "superseding" and data["state"] == "STOPPED"
                           and data["nextRequestSha256"] == flow.sha(flow.encoded(d["replacement"])))
                prior = flow.previous_scope(d["record"])
                flow.check(data["previous"] == prior)
                self.expected = []
                self.seen = self.decision = None
                self.job = {k: d[k] for k in ("id", "revision", "method", "technicalKey", "ownerKey")}
                self.advance("interpreting", request=d["replacement"], profile=d["replacementProfile"],
                             iteration=2, history=[prior])
            elif event == "brief":
                b = data["brief"]
                state = data["state"]
                flow.check(d["state"] == "interpreting" and state in ("clarifying", "needs-contract", "awaiting-confirmation"))
                flow.check(b["mode"] == "operator" and b["request"] == d["request"] and b["decisions"] == self.expected
                           and bool(b["questions"]) == (state == "clarifying"))
                flow.check(b.get("supersedes") == (d["history"][-1] if d["history"] else None))
                if state == "awaiting-confirmation":
                    flow.check(b["criteria"] and flow.profile(b) == d["profile"])
                extras = {}
                if d["method"] == "recorded" and state == "clarifying":
                    extras["suggested"] = flow.strings(data["suggested"], len(b["questions"]), len(b["questions"]))
                if state == "awaiting-confirmation":
                    extras["scopeDelta"] = flow.scope_delta(b)
                self.advance(state, brief=b, digest=flow.sha(flow.encoded(b)), **extras)
            elif event == "plan":
                flow.check(d["state"] == "generating" and data["plan"]["briefSha256"] == d["digest"])
                self.advance("verifying", plan=data["plan"], scopeDelta=flow.scope_delta(d["brief"], data["plan"]))
            elif event == "record":
                self.record(data)
            else:
                raise flow.SourceError("Unknown operator response.")
            self.accounts.event("desk_" + self.job["state"], self.actor, d["id"])
            return {"revision": self.job["revision"]}

    def record(self, data):
        d, r = self.job, data["record"]
        t = r["trace"]
        transitions = {
            ("verifying", "AWAITING_TECHNICAL_REVIEW"): "technical-review",
            ("technical-review", "AWAITING_OWNER_APPROVAL"): "owner-review",
            ("technical-review", "REJECTED"): "rejected",
            ("deciding", "REJECTED"): "rejected",
            ("deciding", "APPROVED"): "approved",
            ("promoting", "PROMOTED"): "promoted",
        }
        state = transitions[(d["state"], t["state"])]
        if d["state"] == "deciding":
            flow.check(self.decision == ("approve" if state == "approved" else "reject"))
        patch = data.get("patch", d.get("patch"))
        source_review.verify_inputs(r)
        flow.check(t["demoMode"] is True and t["scenario"] == d["profile"] and r["brief"] == d["brief"]
                   and r["plan"] == d["plan"] and t["binding"]["briefSha256"] == d["digest"])
        flow.check(r["reviewKeys"] == {"owner": d["ownerKey"], "technical": d["technicalKey"]})
        flow.check(flow.sha(patch.encode()) == t["binding"]["patchSha256"])
        for old in d["history"]:
            flow.check(t["run"] != old["run"] and t["binding"]["evidenceSha256"] != old["evidenceSha256"])
        seen = (t["run"], t["binding"])
        flow.check(not self.seen or seen == self.seen)
        self.seen = seen
        if state == "promoted":
            flow.check(t["promotion"]["candidate_commit"] == t["binding"]["candidateCommit"]
                       and not t["promotion"].get("rolled_back_at")
                       and any(task["key"] == "smoke" and task["status"] == "SUCCEEDED" for task in t["tasks"]))
        self.advance(state, record=r, patch=patch)


class Channel(socketserver.StreamRequestHandler):
    def handle(self):
        uid = struct.unpack("3i", self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
        if uid != os.getuid():
            return
        self.request.settimeout(1250)
        attached = False
        try:
            desk = self.server.desk
            reply = desk.attach(read_message(self.rfile))
            attached = True
            self.wfile.write(flow.encoded(reply))
            while True:
                reply = desk.operator(read_message(self.rfile))
                self.wfile.write(flow.encoded(reply))
                if reply.get("closed"):
                    return
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
            return
        finally:
            if attached:
                desk.detach()


class Listener(getattr(socketserver, "ThreadingUnixStreamServer", object)):
    daemon_threads = True

    def __init__(self, home, desk):
        path = Path(home) / "source-desk.sock"
        info = path.parent.stat()
        flow.check(info.st_uid == os.getuid() and not info.st_mode & 0o077 and not path.is_symlink())
        if path.exists():
            flow.check(stat.S_ISSOCK(path.lstat().st_mode) and path.lstat().st_uid == os.getuid())
            path.unlink()  # platform holds the exclusive home lock
        self.path, self.desk = path, desk
        super().__init__(str(path), Channel)
        os.chmod(path, 0o600)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def close(self):
        self.shutdown()
        self.server_close()
        self.path.unlink(missing_ok=True)
