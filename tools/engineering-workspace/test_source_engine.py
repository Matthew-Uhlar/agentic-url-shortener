"""Opt-in integration test for the disposable trusted Linux worker. All actors are synthetic."""
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
import time
from unittest.mock import patch

import source_flow

from server import Platform, ROOT
from source_flow import DECISIONS, EXAMPLE
from test_workspace import Client


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def synthetic_model(system, data):
    """Protocol double for an unrelated requirement. No model request is made."""
    if system == source_flow.INTERPRET:
        return {"summary": "Restrict new links for one host.",
                "questions": [] if data["answered"] else ["Which host should be declined?"],
                "criteria": ["Reject the named host without changing existing redirects."]}
    require(system == source_flow.GENERATE, "unexpected inference")
    require(data["brief"]["decisions"][0]["answer"] == "blocked.invalid", "missing requester decision")
    src = "shortener/src/main/java/dev/shortener/app/link/DestinationUrlValidator.java"
    test = "shortener/src/test/java/dev/shortener/app/link/DeclinedHostTest.java"
    code = data["files"][src].replace("        return uri;", """        if ("blocked.invalid".equalsIgnoreCase(uri.getHost())) {
            throw new InvalidUrlException("destination host declined");
        }
        return uri;""")
    return {"summary": "Decline blocked.invalid when creating a new link.", "impact": ["Link creation"],
            "tasks": [{"id":"validate", "title":"Validate the host", "dependsOn":[], "files":{src:code}},
                      {"id":"regression", "title":"Test the named host", "dependsOn":["validate"],
                       "files":{test: """package dev.shortener.app.link;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class DeclinedHostTest {
    @Test void checksOnlyTheNamedHost() {
        var validator = new DestinationUrlValidator();
        assertThrows(InvalidUrlException.class, () -> validator.validate("https://BLOCKED.invalid/"));
        assertNotNull(validator.validate("https://example.org/blocked.invalid"));
    }
}
"""}},
                      {"id":"docs", "title":"Document the restriction", "dependsOn":["validate"],
                       "files":{source_flow.DOC:data["files"].get(source_flow.DOC, "") +
                                "\nNew links for blocked.invalid receive HTTP 400. Existing links still work.\n"}}]}


def exercise(client, server, actor, generic=False):
    def submit(action, previous=None, **fields):
        if previous:
            fields.update({k: previous[k] for k in ("id", "revision", "digest")})
        status, _, body = client.call("POST", "/api/source", dict(fields, action=action))
        require(status == 200, f"{action} failed ({status}) {body[:150]}")
        return json.loads(body)

    start = (submit("interpret", mode="local", request="Decline a host for new links.") if generic
             else submit("interpret", mode="example", request=EXAMPLE))
    require(start["state"] == "clarifying" and not start["run"], "premature implementation")
    resolved = submit("answer", start, answers=["blocked.invalid"] if generic else [choices[0] for _, choices in DECISIONS])
    require(resolved["state"] == "awaiting-confirmation" and not resolved["run"], "premature implementation")
    candidate = submit("confirm", resolved)
    require(candidate["run"], "missing run")
    key = candidate["id"]
    url = "/api/workspace/" + key
    ws = server.workspace({"id": actor})

    def wait(expected):
        until = time.monotonic() + 950
        while time.monotonic() < until:
            status, _, body = client.call("GET", url)
            require(status == 200, "read failed")
            record = json.loads(body)
            if not record["commandActive"]:
                trace = record["trace"]
                print("Checkpoint", trace and trace["state"], flush=True)
                if not trace or trace["state"] != expected:
                    actual = ws.trace(key)
                    for task in actual.get("tasks", []):
                        if task["status"] not in ("SUCCEEDED", "PENDING"):
                            print(task["key"], task["status"], str(task.get("error", ""))[:200],
                                  str(task.get("output", ""))[:450], flush=True)
                    for receipt in ws.location(key).rglob("receipt.json"):
                        data = json.loads(receipt.read_bytes())
                        print("Receipt", data.get("state"), str(data.get("reason"))[:240],
                              [c for c in data.get("checks", []) if c.get("result") == "fail"][:4], flush=True)
                    raise RuntimeError("expected " + expected)
                return trace
            time.sleep(6)
        raise RuntimeError("test timed out")

    def action(command, **values):
        status, _, body = client.call("POST", url + "/action", {"command": command, "values": values})
        require(status == 200 and json.loads(body)["accepted"], "demo action failed " + command)

    gate = wait("AWAITING_TECHNICAL_REVIEW")
    require(client.call("GET", url + "/patch")[0] == 200, "bound patch missing")
    binding = gate["binding"]
    stale = dict(binding, briefSha256="0"*64)
    status, _, _ = client.call("POST", url + "/action", {"command":"approve", "values":{
        "role":"technical", "decision":"approve", "binding":stale}})
    require(status == 400, "invalid brief digest reached review")
    action("approve", role="technical", decision="approve", binding=binding)
    wait("AWAITING_OWNER_APPROVAL")
    action("approve", role="owner", decision="approve", binding=binding)
    wait("APPROVED")
    action("promote", binding=binding)
    final = wait("PROMOTED")
    require(any(t["key"] == "smoke" and t["status"] == "SUCCEEDED" for t in final["tasks"]), "smoke missing")
    status, _, body = client.call("GET", url + "/export")
    require(status == 200 and b'"brief":' not in body, "unsafe export")
    evidence = Path(os.environ["WORKFLOW_HOME"]) / "evidence"
    evidence.mkdir(exist_ok=True)
    (evidence / "workspace-sanitized-trace.json").write_bytes(body)
    print("PASS simulated decisions and isolated release smoke")


def main():
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir=os.environ["WORKFLOW_HOME"]) as data:
        server = Platform(ROOT, Path(data), enable_engine=True)
        password = secrets.token_urlsafe(24)
        actor = server.accounts.create("source-tester", password, "admin", initial=True, single_account=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = Client(server)
            require(client.login("source-tester", password)[0] == 200, "login failed")
            if os.environ.get("TEST_SOURCE_GENERIC") == "1":
                print("SYNTHETIC model transport, genuine worker and verifier", flush=True)
                with patch.dict(os.environ, URL_SOURCE_MODEL="synthetic-test"), patch.object(source_flow, "model", synthetic_model):
                    exercise(client, server, actor, generic=True)
            else:
                exercise(client, server, actor)
        finally:
            server.shutdown()
            server.close()
            thread.join(5)


if __name__ == "__main__":
    main()
