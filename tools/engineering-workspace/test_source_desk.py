"""Local authorization, freshness and consent tests. No model calls or remote workers."""
import io
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from server import Platform, ROOT
import source_agent as agent
import source_desk as desk
import source_flow as flow
import source_operator as operator
import source_exchange as exchange_io
from test_workspace import Client, passphrase


TECH = "ab" * 32
OWNER = "cd" * 32


class DeskTest(unittest.TestCase):
    def setUp(self):
        self.accounts = Mock()
        self.accounts.session.return_value = {"id": "admin", "role": "admin"}
        self.live = True
        self.desk = desk.Desk(self.accounts, lambda: self.live)
        self.desk.attach({"method": "operator", "technicalKey": TECH})

    def msg(self, action, **values):
        d = self.desk.job
        return dict(action=action, id=d["id"], revision=d["revision"], **values)

    def browser(self, action, **values):
        return self.desk.browser("session", "admin", self.msg(action, **values))

    def peer(self, event, **values):
        return self.desk.operator(dict(event=event, id=self.desk.job["id"],
                                       revision=self.desk.job["revision"], **values))

    def start(self):
        return self.browser("start", request=desk.LABEL_REQUEST, technicalKey=TECH,
                            ownerKey=OWNER, profile="labeled-links")

    def test_one_operator_one_session_no_browser_impersonation(self):
        with self.assertRaises(flow.SourceError):
            self.desk.attach({"method": "operator", "technicalKey": TECH})
        with self.assertRaises(flow.SourceError):
            self.browser("start", request="Change links", technicalKey=TECH, ownerKey=TECH, profile="source-change")
        self.start()
        self.assertEqual(self.desk.browser("other", "admin", {"action": "status"})["state"], "occupied")
        with self.assertRaises(flow.SourceError):
            self.desk.browser("other", "admin", self.msg("stop"))
        with self.assertRaises(flow.SourceError):
            self.browser("record", record={})
        message = self.peer("next")
        self.assertEqual(set(message), {"request", "ownerKey", "profile", "action", "revision"})
        self.assertEqual(self.peer("next"), {"wait": True})
        self.desk.detach()
        self.assertEqual(self.desk.job["state"], "failed")

    def test_expired_session_never_reaches_operator(self):
        self.start()
        self.accounts.session.return_value = None
        self.assertEqual(self.peer("next"), {"closed": True})
        self.assertEqual(self.desk.job["state"], "stopped")

    def test_idle_poll_rechecks_auth_without_extending_it(self):
        self.start()
        self.peer("next")
        self.accounts.session.return_value = None
        self.assertEqual(self.peer("next"), {"closed": True})
        self.accounts.session.assert_called_with("session", touch=False)
        self.assertEqual(self.desk.job["state"], "stopped")

    def test_lifecycle_closure_and_stop_block_late_results(self):
        self.start()
        self.peer("next")
        self.live = False
        self.assertEqual(self.peer("check"), {"closed": True})
        self.assertEqual(self.peer("brief", state="clarifying"), {"closed": True})

    def test_answers_and_confirmed_digest_cannot_change(self):
        self.start()
        self.peer("next")
        b = agent.start(desk.LABEL_REQUEST)["brief"]
        b.update(questions=[{"question": "Who can see it?", "choices": []}], criteria=[])
        self.peer("brief", state="clarifying", brief=b)
        with self.assertRaises(flow.SourceError):
            self.browser("confirm", digest=self.desk.job["digest"])
        stale = self.msg("answer", answers=["Everyone."])
        self.browser("answer", answers=["Everyone."])
        self.assertRaises(flow.SourceError, self.desk.browser, "session", "admin", stale)
        self.assertEqual(self.peer("next")["answers"], ["Everyone."])
        updated = dict(b, questions=[], criteria=["Public labels."], contractProfile="labeled-links")
        self.assertRaises(flow.SourceError, self.peer, "brief", state="awaiting-confirmation", brief=updated)
        updated["decisions"] = [{"question": "Who can see it?", "answer": "Everyone."}]
        self.peer("brief", state="awaiting-confirmation", brief=updated)
        self.assertRaises(flow.SourceError, self.browser, "confirm", digest="0"*64)
        self.browser("confirm", digest=self.desk.job["digest"])
        self.assertRaises(flow.SourceError, self.browser, "promote", evidence="0"*64)
        self.browser("stop")
        self.assertEqual(self.peer("next"), {"closed": True})

    def verified_for_revision(self, approved=False):
        # Reuse the public signed exercise in memory only to set up a review checkpoint.
        record, _ = operator.recorded_example()
        self.start()
        self.peer("next")
        if not approved:
            record["trace"]["approvals"] = record["trace"]["approvals"][:1]
        self.desk.advance("approved" if approved else "owner-review", record=record,
                          brief=record["brief"], plan=record["plan"], digest="old")
        return record

    def test_scope_change_retires_before_generation_and_retains_deadline(self):
        record = self.verified_for_revision(True)
        previous = flow.previous_scope(record)
        original = self.desk.job
        started = self.desk.started
        stale = self.msg("promote", evidence=previous["evidenceSha256"])
        change = {"profile": "source-change", "request": "Instead preview the hostname.",
                  "evidence": previous["evidenceSha256"]}
        self.assertRaises(flow.SourceError, self.browser, "revise", **dict(change, evidence="0" * 64))
        self.assertRaises(flow.SourceError, self.browser, "revise", **dict(change, request=original["request"]))
        self.assertEqual(self.browser("revise", **change)["state"], "superseding")
        self.assertRaises(flow.SourceError, self.desk.browser, "session", "admin", stale)
        self.assertEqual(self.peer("next")["action"], "revise")
        self.assertRaises(flow.SourceError, self.browser, "promote", evidence=previous["evidenceSha256"])
        digest = flow.sha(flow.encoded(change["request"]))
        self.assertRaises(flow.SourceError, self.peer, "superseded", previous=previous,
                          state="STOPPED", nextRequestSha256="0" * 64)
        self.peer("superseded", previous=previous, state="STOPPED", nextRequestSha256=digest)
        d = self.desk.job
        self.assertEqual((d["id"], d["ownerKey"], self.desk.started), (original["id"], OWNER, started))
        self.assertEqual((d["iteration"], d["history"], d["canRevise"]), (2, [previous], False))
        self.assertEqual(previous["approvals"], ["TECHNICAL", "OWNER"])
        self.assertFalse(set(d) & {"record", "plan", "patch", "digest", "brief"})
        b = agent.start(change["request"])["brief"]
        b.update(questions=[{"question": "What output?", "choices": []}], criteria=[])
        self.assertRaises(flow.SourceError, self.peer, "brief", state="clarifying", brief=b)
        b["supersedes"] = previous
        self.peer("brief", state="clarifying", brief=b)
        self.browser("answer", answers=["Only the hostname"])
        self.peer("next")
        b = dict(b, decisions=[{"question": "What output?", "answer": "Only the hostname"}],
                 questions=[], criteria=["Show the hostname."])
        self.peer("brief", state="awaiting-confirmation", brief=b)
        self.assertEqual(self.desk.job["scopeDelta"]["addedCriteria"], b["criteria"])
        self.assertRaises(flow.SourceError, self.browser, "confirm", digest="old")
        self.browser("confirm", digest=flow.sha(flow.encoded(b)))
        self.peer("next")
        self.peer("plan", plan={"briefSha256": flow.sha(flow.encoded(b)),
                               "tasks": [{"targetPaths": ["Preview.java", previous["paths"][0]]}]})
        self.assertEqual(self.desk.job["scopeDelta"]["addedPaths"], ["Preview.java"])
        self.assertEqual(self.desk.job["scopeDelta"]["retainedPaths"], previous["paths"][:1])
        self.assertRaises(flow.SourceError, self.browser, "revise", **change)
        self.assertRaises(flow.SourceError, self.browser, "promote", evidence=previous["evidenceSha256"])

    def test_supersession_stops_on_auth_loss_and_recorded_mode_cannot_revise(self):
        record = self.verified_for_revision()
        change = dict(profile="source-change", request="Change the preview",
                      evidence=record["trace"]["binding"]["evidenceSha256"])
        self.desk.job["method"] = "recorded"
        self.desk.advance("owner-review")
        self.assertRaises(flow.SourceError, self.browser, "revise", **change)
        self.desk.job["method"] = "operator"
        self.desk.advance("owner-review")
        self.browser("revise", **change)
        self.accounts.session.return_value = None
        self.assertEqual(self.peer("next"), {"closed": True})
        self.assertEqual(self.desk.job["state"], "stopped")

    @patch("builtins.print")
    def test_operator_checks_existing_owner_signature_before_sending_decision(self, _):
        # Replay an already published demo decision in memory. No signing, worker or promotion.
        record, response = operator.recorded_example()
        trace = record["trace"]
        decision = dict(decision="approve", signature=trace["approvals"][1]["provenance"].split(":")[1])
        command = dict(action="decide", evidence=trace["binding"]["evidenceSha256"], **decision)
        channel = Mock()
        channel.next.side_effect = [command, InterruptedError("stopped before promotion")]
        snapshots = iter([("AWAITING_TECHNICAL_REVIEW", 0), ("AWAITING_OWNER_APPROVAL", 1), ("APPROVED", 2)])

        def checkpoint(peer, directory, states, *args):
            state, count = next(snapshots)
            self.assertIn(state, states)
            if not count:
                path = ROOT / "docs/evidence/publication/source-proof.patch"
                with (directory / "candidate.patch").open("xb") as file:
                    file.write(path.read_bytes())
                (directory / "candidate.patch").chmod(0o600)
            current = dict(trace, state=state, promotion={}, approvals=trace["approvals"][:count])
            current["tasks"] = [dict(t, status="PENDING") if t["key"] in ("promote", "smoke") else t
                                for t in trace["tasks"]]
            return dict(record, trace=current)

        data = dict(brief=record["brief"], response=response)
        with tempfile.TemporaryDirectory() as tmp, patch.object(operator, "intake", return_value=data), \
                patch.object(operator, "checkpoint", side_effect=checkpoint):
            self.assertRaises(InterruptedError, operator.execute, channel, Path(tmp), record["reviewKeys"], {}, True)
            self.assertEqual(json.loads((Path(tmp) / "owner.json").read_bytes()), decision)
            self.assertFalse((Path(tmp) / "promote.json").exists())

    @patch("builtins.print")
    @patch.object(operator, "execute")
    def test_operator_waits_for_exact_retirement_receipt(self, execute, _):
        record = self.verified_for_revision()
        prior = flow.previous_scope(record)
        change = dict(action="revise", request="Change the preview.", evidence=prior["evidenceSha256"])
        ack = dict(previous=prior, state="STOPPED", nextRequestSha256=flow.sha(flow.encoded(change["request"])))
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            reply = folder / "superseded.json"
            agent.save(reply, dict(ack, nextRequestSha256="0" * 64))
            reply.chmod(0o600)
            channel = Mock()
            args = channel, folder, record["reviewKeys"], change, record, False
            self.assertRaises(flow.SourceError, operator.revise, *args)
            execute.assert_not_called()
            agent.save(reply, ack)
            reply.chmod(0o600)
            operator.revise(*args)
            execute.assert_called_once_with(channel, folder / "revision-2", record["reviewKeys"],
                                            dict(change, supersedes=prior), False)
            agent.save(folder / "cancel.json", {"cancelled": True})
            self.assertRaises(flow.SourceError, exchange_io.available, folder / "revision-2", time.monotonic() + 100)

    def test_wire_rejects_invalid_frames_and_duplicate_keys(self):
        for payload in (b"{}", b"[]\n", b'{"v":1,"v":2}\n', b"x" * desk.LIMIT + b"\n"):
            self.assertRaises(ValueError, desk.read_message, io.BytesIO(payload))

    @patch("builtins.print")
    @patch("builtins.input", return_value="")
    @patch.object(agent, "ask")
    def test_no_implicit_model_use(self, ask, *_):
        self.assertRaises(flow.SourceError, operator.intake, Mock(), {"request": "Update", "profile": "source-change"}, False)
        ask.assert_not_called()

    @patch("builtins.print")
    @patch("builtins.input", return_value="SEND")
    @patch.object(agent, "ask")
    def test_fresh_adapter_asks_before_generating(self, ask, *_):
        ch = Mock()
        def answer(action):
            if action == "answer":
                return {"answers": ["Anyone with the code."]}
            self.assertEqual(action, "confirm")
            brief = ch.send.call_args.kwargs["brief"]
            self.assertEqual(brief["decisions"][0]["answer"], "Anyone with the code.")
            return {"digest": flow.sha(flow.encoded(brief))}
        ch.next.side_effect = answer
        example = json.loads((ROOT/"scenarios/labeled-links/example/response.json").read_bytes())
        ask.side_effect = [
            {"questions": ["Who sees it?"], "summary": "Add a label.", "criteria": []},
            {"questions": [], "summary": "Public label.", "criteria": ["Public on lookup."]}, example]
        request = {"request": "Add an optional caption to link creation.", "profile": "source-change"}
        data = operator.intake(ch, request, False)
        self.assertEqual(data["state"], "ready-for-verification")
        self.assertEqual([c.args[0] for c in ask.call_args_list], [flow.INTERPRET, flow.INTERPRET, flow.GENERATE])
        self.assertEqual([c.args[0] for c in ch.send.call_args_list].count("check"), 3)


class ExchangeTest(unittest.TestCase):
    def test_preexisting_cancel_and_expiry_are_enforced(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exchange_io.validate(root, empty=True)
            self.assertRaises(flow.SourceError, exchange_io.available, root, time.monotonic()-1)
            agent.save(root/"cancel.json", {"cancelled": True})
            self.assertRaises(flow.SourceError, exchange_io.available, root, time.monotonic()+100)
            self.assertRaises(flow.SourceError, exchange_io.validate, root, empty=True)

    def test_rejects_linked_input_and_open_exchange(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"link").symlink_to("key")
            self.assertRaises(flow.SourceError, exchange_io.read_json, root/"link", 4096)
            root.chmod(0o755)
            self.assertRaises(flow.SourceError, exchange_io.validate, root)
            root.chmod(0o700)


class HttpTest(unittest.TestCase):
    def test_admin_csrf_and_operator_disconnect(self):
        with tempfile.TemporaryDirectory() as directory:
            web = Platform(ROOT, Path(directory), source_desk=True)
            thread = threading.Thread(target=web.serve_forever, daemon=True)
            thread.start()
            try:
                admin, reviewer = Client(web), Client(web)
                a, b = passphrase(), passphrase()
                actor = web.accounts.create("owner", a, "admin", initial=True)
                web.accounts.create("tester", b, "reviewer", actor)
                path = "/api/desk"
                status = {"action": "status"}
                self.assertEqual(admin.call("POST", path, status)[0], 401)
                reviewer.login("tester", b)
                self.assertEqual(reviewer.call("POST", path, status)[0], 403)
                admin.login("owner", a)
                self.assertEqual(admin.call("POST", path, status, {"X-CSRF-Token":"invalid"})[0], 403)
                with socket.socket(socket.AF_UNIX) as peer:
                    peer.connect(str(web.desk_listener.path))
                    peer.sendall(flow.encoded({"method":"operator", "technicalKey": TECH}))
                    with peer.makefile("rb") as stream:
                        self.assertIn("id", desk.read_message(stream))
                    d = json.loads(admin.call("POST", path, status)[2])
                    self.assertEqual(d["state"], "ready")
                    body = dict(id=d["id"], revision=d["revision"], action="start", technicalKey=TECH,
                                request="Change links.", ownerKey=OWNER, profile="source-change")
                    self.assertEqual(admin.call("POST", path, body)[0], 200)
                    self.assertEqual(admin.call("POST", path, body)[0], 409)
                for _ in range(50):
                    if web.desk.job["state"] == "failed":
                        break
                    time.sleep(.02)
                self.assertEqual(web.desk.job["state"], "failed")
            finally:
                web.shutdown()
                web.close()
                thread.join(5)


if __name__ == "__main__":
    unittest.main()
