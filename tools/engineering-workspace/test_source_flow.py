"""Loopback source intake against real journals, with model I/O and worker dispatch mocked."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

import source_flow as flow
from server import Platform, ROOT
from test_workspace import Client, passphrase


REQUEST = "Add a label to new links."
ANSWERS = [options[0] for _, options in flow.DECISIONS]
MAIN = "shortener/src/main/java/dev/shortener/app/link/Label.java"
TEST = "shortener/src/test/java/dev/shortener/app/link/LabelTest.java"


def interpretation(*questions):
    return {"summary": "Support link labels.", "questions": list(questions),
            "criteria": ["The label appears on the link detail page."]}


def proposal():
    # Minimal model payload for admission tests. No generated code executes in this suite.
    return {"summary": "Include a label.", "impact": ["Link details"],
            "tasks": [
                {"id": "label", "title": "Add a label", "dependsOn": [],
                 "files": {MAIN: "package dev.shortener.app.link;\nrecord Label(String text) {}\n"}},
                {"id": "tests", "title": "Test label", "dependsOn": ["label"],
                 "files": {TEST: "package dev.shortener.app.link;\nclass LabelTest {}\n"}},
                {"id": "docs", "title": "Describe label", "dependsOn": ["label"],
                 "files": {flow.DOC: "# Link labels\n"}}]}


class SourceFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        home = tempfile.TemporaryDirectory()
        cls.addClassCleanup(home.cleanup)
        cls.server = Platform(ROOT, Path(home.name))
        worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join, 5)
        cls.addClassCleanup(cls.server.close)
        cls.addClassCleanup(cls.server.shutdown)
        secret = cls.secret = passphrase()
        cls.owner = cls.server.accounts.create("operator", secret, "admin", initial=True)
        cls.admin = Client(cls.server)
        if cls.admin.login("operator", secret)[0] != 200:
            raise RuntimeError("Synthetic login failed")
        cls.ws = cls.server.workspace({"id": cls.owner})

    def setUp(self):
        # Each test exercises its own HTTP sequence within the per-minute request budget.
        with self.server.guard:
            self.server.rates.pop("source-" + self.owner, None)
        self.enterContext(patch.dict(os.environ, URL_SOURCE_MODEL="synthetic:local"))
        self.connection = Mock()
        transport = SimpleNamespace(HTTPConnection=self.connection, HTTPException=http.client.HTTPException)
        # Only patch source_flow's module reference. The real loopback test client still uses http.client.
        self.enterContext(patch.object(flow, "http", SimpleNamespace(client=transport)))
        self.client = self.connection.return_value
        self.client.getresponse.return_value.status = 200

    def replies(self, *results):
        self.client.getresponse.return_value.read.side_effect = [
            json.dumps({"done": True, "response": json.dumps(value)}).encode() for value in results]

    def call(self, action, previous=None, *, expected=200, **data):
        if previous:
            data.update({k: previous[k] for k in ("id", "revision", "digest")})
        status, _, body = self.admin.call("POST", "/api/source", dict(data, action=action))
        self.assertEqual(expected, status, body[:200])
        return json.loads(body)

    def example(self):
        return self.call("interpret", mode="example", request=flow.EXAMPLE)

    def test_admin_and_csrf_are_required_before_model_use(self):
        request = {"action": "interpret", "mode": "local", "request": REQUEST}
        other = Client(self.server)
        self.assertEqual(401, other.call("POST", "/api/source", request)[0])
        password = passphrase()
        self.server.accounts.create("reader", password, "reviewer", self.owner)
        self.assertEqual(200, other.login("reader", password)[0])
        self.assertEqual(403, other.call("POST", "/api/source", request)[0])
        self.assertEqual(403, self.admin.call("POST", "/api/source", request,
                                             headers={"X-CSRF-Token": "invalid"})[0])
        self.connection.assert_not_called()

    def test_private_source_and_export_even_on_shared_account(self):
        marker = "private-synthetic-needle"
        draft = self.call("interpret", mode="guidance", request=marker)
        url = "/api/workspace/" + draft["id"]
        status, _, export = self.admin.call("GET", url + "/export")
        self.assertEqual(200, status)
        self.assertNotIn(marker.encode(), export)
        other = Client(self.server)
        self.assertEqual(200, other.login("operator", self.secret)[0])
        self.assertNotIn(draft["id"].encode(), other.call("GET", "/api/workspace")[2])
        self.assertEqual(404, other.call("GET", url)[0])
        self.assertEqual(422, other.call("POST", "/api/source", {"action":"read","id":draft["id"]})[0])
        self.assertEqual(200, self.admin.call("GET", url)[0])

    def test_missing_answers_stale_revisions_and_unapproved_choices(self):
        draft = self.example()
        self.assertEqual("clarifying", draft["state"])
        self.call("confirm", draft, expected=422)
        for answers in [ANSWERS[:-1], [""] + ANSWERS[1:], ["unexpected"] + ANSWERS[1:]]:
            with self.subTest(answers=answers):
                self.call("answer", draft, answers=answers, expected=422)
        ready = self.call("answer", draft, answers=ANSWERS)
        self.assertEqual("awaiting-confirmation", ready["state"])
        self.assertGreater(ready["revision"], draft["revision"])
        self.call("answer", draft, answers=ANSWERS, expected=422)
        self.call("confirm", dict(ready, digest=draft["digest"]), expected=422)
        self.call("confirm", dict(ready, revision=draft["revision"]), expected=422)
        self.assertIsNone(self.call("read", ready)["plan"])
        self.connection.assert_not_called()

    def test_amendment_retires_old_answers_and_different_scope_stops(self):
        prior = self.call("answer", self.example(), answers=ANSWERS)
        revised = self.call("revise", prior, mode="example", request=flow.EXAMPLE)
        self.assertNotEqual(prior["id"], revised["id"])
        self.assertEqual([], revised["brief"]["decisions"])
        self.assertEqual("superseded", self.call("read", prior)["state"])
        self.call("confirm", prior, expected=422)
        changed = [flow.DECISIONS[0][1][1]] + ANSWERS[1:]
        blocked = self.call("answer", revised, answers=changed)
        self.assertEqual("needs-contract", blocked["state"])
        self.call("confirm", blocked, expected=422)
        self.call("interpret", mode="example", request=REQUEST, expected=422)
        self.connection.assert_not_called()

    def test_guidance_and_disabled_model_never_admit_a_change(self):
        with patch.dict(os.environ, URL_SOURCE_MODEL=""):
            self.assertFalse(self.call("capabilities")["modelAvailable"])
            self.call("interpret", mode="local", request=REQUEST, expected=422)
            start = self.call("interpret", mode="guidance", request=REQUEST)
            blocked = self.call("answer", start, answers=["Creators", "Keep old links", "Show the label"])
            self.assertEqual("needs-model", blocked["state"])
            self.call("confirm", blocked, expected=422)
        self.connection.assert_not_called()

    def test_generic_followup_and_plan_are_bound_to_the_confirmed_answers(self):
        self.replies(dict(interpretation("Who sees labels?"), criteria=[]), interpretation("How long?"),
                     interpretation(), proposal())
        first = self.call("interpret", request=REQUEST, mode="local")
        second = self.call("answer", first, answers=["Creators"])
        self.assertEqual("How long?", second["brief"]["questions"][0]["question"])
        self.call("confirm", second, expected=422)
        ready = self.call("answer", second, answers=["While the link exists"])
        self.assertEqual("awaiting-confirmation", ready["state"])
        self.assertEqual(3, self.connection.call_count)
        result = self.call("confirm", ready)
        self.assertEqual("plan-only", result["state"])
        self.assertIsNone(result["run"])
        requests = [json.loads(c.args[2]) for c in self.client.request.call_args_list]
        self.assertEqual([flow.INTERPRET] * 3 + [flow.GENERATE], [r["system"] for r in requests])
        self.assertEqual(ready["brief"], json.loads(requests[-1]["prompt"])["brief"])
        self.assertEqual(["Creators", "While the link exists"],
                         [a["answer"] for a in json.loads(requests[2]["prompt"])["answered"]])
        self.assertEqual("local-model", result["plan"]["provenance"])
        self.assertEqual(ready["digest"], result["plan"]["briefSha256"])
        self.assertEqual(["implementation", "testing", "documentation"],
                         [t["stage"] for t in result["plan"]["tasks"]])
        source, = self.ws.location(result["id"]).glob("source-*")
        spec = json.loads((source / "scenario.json").read_bytes())
        self.assertEqual("source-change", spec["id"])
        changes = source / "changes"
        self.assertEqual(spec["proposal"]["planSha256"], hashlib.sha256((changes / "plan.json").read_bytes()).hexdigest())
        for task in result["plan"]["tasks"]:
            part = (changes / "tasks" / (task["id"] + ".json")).read_bytes()
            self.assertEqual(task["sha256"], hashlib.sha256(part).hexdigest())
            self.assertEqual(ready["digest"], json.loads(part)["briefSha256"])
        self.call("confirm", ready, expected=422)
        self.assertEqual(4, self.connection.call_count)

    def test_ambiguity_and_changed_inputs_hold_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / flow.BASE
            base.mkdir(parents=True)
            (base / "notes.md").write_text("Unreviewed text")
            with self.assertRaises(flow.SourceError):
                flow.context(Path(tmp))
        self.connection.assert_not_called()
        self.replies(interpretation("Which visitors can see labels?"), interpretation())
        opened = self.call("interpret", request=REQUEST, mode="local")
        ready = self.call("answer", opened, answers=["Only the creator"])
        with patch.object(flow, "context", return_value={"different.java": "changed"}):
            self.call("confirm", ready, expected=422)
        self.assertEqual(2, self.connection.call_count)
        self.assertIsNone(self.call("read", ready)["plan"])

    def test_failed_generation_does_not_consume_confirmation_or_use_example(self):
        self.replies(interpretation())
        ready = self.call("interpret", mode="local", request=REQUEST)
        self.client.getresponse.side_effect = OSError("private failure details")
        error = self.call("confirm", ready, expected=422)
        self.assertNotIn("private failure", str(error))
        self.assertIn("No fallback", str(error))
        self.assertEqual(ready, self.call("read", ready))
        self.assertFalse(list(self.ws.location(ready["id"]).glob("source-*")))
        self.assertEqual(2, self.connection.call_count)

    def test_rejects_unsafe_files_and_plans_before_writing(self):
        self.replies(interpretation())
        ready = self.call("interpret", mode="local", request=REQUEST)
        for path in ("../outside.java", "shortener/pom.xml", "runner/Probe.java",
                     "shortener/src/main/resources/db/migration/V1__links.sql",
                     "shortener/src/test/java/dev/shortener/app/web/LinkApiIntegrationTest.java", TEST):
            with self.subTest(path=path):
                invalid = proposal()
                invalid["tasks"][0]["files"][path] = "forbidden\n"
                self.replies(invalid)
                self.call("confirm", ready, expected=422)
        for invalid_edge in ("docs", "unknown"):
            invalid = proposal()
            invalid["tasks"][0]["dependsOn"] = [invalid_edge]
            self.replies(invalid)
            self.call("confirm", ready, expected=422)
        self.assertEqual(ready, self.call("read", ready))
        self.assertFalse(list(self.ws.location(ready["id"]).glob("source-*")))

    def test_confirmed_example_submits_one_isolated_run_and_no_approvals(self):
        ready = self.call("answer", self.example(), answers=ANSWERS)
        run = str(uuid.uuid4())
        with (patch.object(self.ws, "enabled", True),
              patch.object(self.ws, "cli", return_value={"run": run, "demoMode": True}) as cli,
              patch.object(self.ws, "launch") as launch):
            result = self.call("confirm", ready)
            self.call("confirm", ready, expected=422)
        self.assertEqual("submitted", result["state"])
        self.assertEqual(run, result["run"])
        self.assertEqual("recorded-example", result["plan"]["provenance"])
        source, = self.ws.location(ready["id"]).glob("source-*")
        cli.assert_called_once_with(ready["id"], ["submit", "--scenario", str(source)])
        launch.assert_called_once_with(ready["id"], ["run", "--run", run], "verify source")
        self.connection.assert_not_called()


if __name__ == "__main__":
    unittest.main()
