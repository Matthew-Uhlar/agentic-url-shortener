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
