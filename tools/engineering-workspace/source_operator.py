"""Connect one attended model session to one reviewer and a separate isolated worker.

The connection is initiated by the operator. Only the fixed adapter can invoke
the model. The worker receives data files, never a browser session or CLI login.
"""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

import source_agent as agent
import source_exchange as exchange_io
from source_desk import read_message, PUBLIC_KEY, LIMIT
import source_flow as flow
import source_review as review

ROOT = agent.ROOT


def recorded_example():
    source = ROOT / "docs/evidence/publication/source-proof.json"
    original = json.loads(source.read_bytes(), object_pairs_hook=flow.unique)
    review.verify(original, source.with_suffix(".patch").read_bytes())
    path = ROOT / "scenarios/labeled-links/example/response.json"
    response = json.loads(path.read_bytes(), object_pairs_hook=flow.unique)
    flow.check(flow.sha(flow.encoded(response)) == original["responseSha256"])
    return original, response


class Channel:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.id = self.revision = None

    def exchange(self, **message):
        payload = flow.encoded(message)
        flow.check(len(payload) <= LIMIT)
        self.writer.write(payload)
        self.writer.flush()
        result = read_message(self.reader)
        if result.get("closed"):
            raise InterruptedError("The reviewer stopped the handoff or the session expired.")
        self.revision = result.get("revision", self.revision)
        return result

    def send(self, event, **fields):
        return self.exchange(id=self.id, revision=self.revision, event=event, **fields)

    def next(self, expected):
        while True:
            result = self.send("next")
            if not result.get("wait"):
                flow.check(result["action"] in expected if isinstance(expected, tuple) else result["action"] == expected)
                return result
            time.sleep(1)


def consent(channel, command, data):
    brief = data["brief"]
    print("Requested operation", command)
    print("Request and decisions", json.dumps([brief["request"], brief["decisions"]], ensure_ascii=True))
    if "supersedes" in brief:
        print("Previous scope for comparison", json.dumps(brief["supersedes"], ensure_ascii=True))
    if command == "confirm":
        print("Confirmed scope", json.dumps([brief["summary"], brief["criteria"]], ensure_ascii=True))
        print("Generation sends the confirmed brief and the fixed Java source to Codex.")
    else:
        print("Interpretation sends the request, prior answers and the file inventory to Codex.")
    flow.check(input("Use one turn of your signed-in ChatGPT allowance? Type SEND > ") == "SEND",
               "Operator declined. No fallback.")
    channel.send("check")


def intake(channel, request, recorded):
    data = agent.start(request["request"])
    if "supersedes" in request:
        flow.check(not recorded)
        data["brief"]["supersedes"] = request["supersedes"]
    label = request["profile"] == "labeled-links"
    if recorded:
        original, response = recorded_example()
        brief = original["brief"]
        flow.check(label and request["request"] == brief["request"])
        questions = [{"question": q, "choices": []} for q, _ in original["answers"]]
        suggested = [a for _, a in original["answers"]]
        channel.send("brief", state="clarifying", suggested=suggested,
                     brief=dict(data["brief"], summary=request["request"], criteria=[], questions=questions))
        flow.check(channel.next("answer")["answers"] == suggested)
        data.update(brief=brief, calls=original["calls"], state="awaiting-confirmation")
    else:
        command, value = "interpret", None
        while True:
            if command == "answer":
                print("Answers to send", json.dumps(value, ensure_ascii=True))
            consent(channel, command, data)
            agent.run(data, command, value)
            if data["state"] != "clarifying":
                break
            channel.send("brief", state="clarifying", brief=data["brief"])
            command, value = "answer", channel.next("answer")["answers"]
        if data["state"] == "needs-contract":
            channel.send("brief", state=data["state"], brief=data["brief"])
            return None
        if label:
            agent.run(data, "select-contract", "labeled-links")
    brief = data["brief"]
    digest = flow.sha(flow.encoded(brief))
    flow.check(flow.profile(brief) == request["profile"] and not brief["questions"] and brief["criteria"])
    channel.send("brief", state="awaiting-confirmation", brief=brief)
    flow.check(channel.next("confirm")["digest"] == digest)
    if recorded:
        data.update(state="ready-for-verification", briefSha256=digest, response=response, rehearsal=True)
    else:
        consent(channel, "confirm", data)
        agent.run(data, "confirm", digest)
    return data


def checkpoint(channel, directory, states, timeout=1240):
    end = time.monotonic() + timeout
    path = directory / "record.json"
    while time.monotonic() < end:
        if ((directory / "failed.json").exists()
                or (directory.name == "revision-2" and (directory.parent / "failed.json").exists())):
            raise ValueError("Isolated verification did not complete. Inspect the private worker.")
        if path.is_file() and (directory / "candidate.patch").is_file():
            result = exchange_io.read_json(path, 500000)
            if result["trace"]["state"] in states:
                return result
        channel.send("check")
        time.sleep(2)
    raise TimeoutError("No new worker checkpoint. No automatic resubmission.")


def run(channel, directory, technical, recorded=False):
    flow.check(PUBLIC_KEY.fullmatch(technical))
    exchange_io.validate(directory, empty=True)
    channel.id = channel.exchange(method="recorded" if recorded else "operator", technicalKey=technical)["id"]
    request = channel.next("start")
    keys = {"owner": request["ownerKey"], "technical": technical}
    flow.check(PUBLIC_KEY.fullmatch(keys["owner"]) and keys["owner"] != technical)
    execute(channel, directory, keys, request, recorded)


def execute(channel, directory, keys, request, recorded):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    data = intake(channel, request, recorded)
    if data is None:
        agent.save(directory/"cancel.json", {"cancelled": True})
        return
    with tempfile.TemporaryDirectory() as scratch:
        plan = flow.materialize(ROOT, Path(scratch)/"review", data["brief"], data["response"])
    channel.send("plan", plan=plan)
    flow.check(not any(directory.iterdir()))
    agent.save(directory/"reviewers.json", keys)
    agent.save(directory/"candidate.json", data)
    print("Submitted to isolated worker. Waiting for tests.", flush=True)
    r = checkpoint(channel, directory, {"AWAITING_TECHNICAL_REVIEW"})
    change = directory / "candidate.patch"
    patch = exchange_io.read_bytes(change, 600000)
    binding = r["trace"]["binding"]
    run_id = r["trace"]["run"]

    def publish(record, roles):
        flow.check(record["reviewKeys"] == keys and record["trace"]["run"] == run_id
                   and record["trace"]["binding"] == binding and record["brief"] == data["brief"]
                   and record["plan"] == plan)
        if record["trace"]["state"] == "REJECTED":
            review.verify(record, patch)
        else:
            review.verify_decisions(record, patch, roles)
        channel.send("record", record=record, patch=patch.decode())

    publish(r, [])
    print("Technical review required. Review record.json and candidate.patch before signing.", flush=True)
    r = checkpoint(channel, directory, {"AWAITING_OWNER_APPROVAL", "REJECTED"}, 1100)
    if r["trace"]["state"] == "REJECTED":
        publish(r, [])
        return
    review.verify(r, patch)
    publish(r, ["TECHNICAL"])
    command = channel.next(("decide", "revise"))
    if command["action"] == "revise":
        return revise(channel, directory, keys, command, r, recorded)
    flow.check(command["evidence"] == binding["evidenceSha256"] and command["decision"] in ("approve", "reject"))
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(keys["owner"])).verify(
        base64.b64decode(command["signature"], validate=True), review.message(r, "owner", command["decision"]))
    channel.send("check")
    agent.save(directory/"owner.json", {k: command[k] for k in ("decision", "signature")})
    r = checkpoint(channel, directory, {"APPROVED", "REJECTED"})
    flow.check(r["trace"]["state"] == ("APPROVED" if command["decision"] == "approve" else "REJECTED"))
    publish(r, ["TECHNICAL", "OWNER"])
    if r["trace"]["state"] == "REJECTED":
        return
    flow.check(command["decision"] == "approve")
    command = channel.next(("promote", "revise"))
    if command["action"] == "revise":
        return revise(channel, directory, keys, command, r, recorded)
    flow.check(command["evidence"] == binding["evidenceSha256"])
    channel.send("check")
    agent.save(directory/"promote.json", {"run": run_id, "evidenceSha256": command["evidence"]})
    r = checkpoint(channel, directory, {"PROMOTED"})
    review.verify(r, patch)
    publish(r, ["TECHNICAL", "OWNER"])
    print("Verified both decisions, isolated promotion and smoke result.")


def revise(channel, directory, keys, command, record, recorded):
    """Retire the exact old run before starting a second interpretation."""
    previous = flow.previous_scope(record)
    flow.check(not recorded and "supersedes" not in record["brief"]
               and command["evidence"] == previous["evidenceSha256"]
               and command["request"] != previous["request"])
    channel.send("check")
    agent.save(directory / "revise.json", {"request": command["request"], "previousSha256": previous["recordSha256"]})
    end = time.monotonic() + 60
    ack = directory / "superseded.json"
    while not ack.is_file():
        flow.check(not (directory / "failed.json").exists() and time.monotonic() < end,
                   "No confirmed retirement. Check the worker before resubmitting.")
        channel.send("check")
        time.sleep(1)
    accepted = exchange_io.read_json(ack, 32000)
    flow.check(accepted == {"previous": previous, "state": "STOPPED",
                            "nextRequestSha256": flow.sha(flow.encoded(command["request"]))})
    channel.send("superseded", **accepted)
    target = directory / "revision-2"
    target.mkdir(mode=0o700)
    exchange_io.validate(target, empty=True)
    print("Earlier scope retired. Use revision-2 for the new technical review.", flush=True)
    return execute(channel, target, keys, dict(command, supersedes=previous), False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--socket", type=Path, help="Private local gateway socket for a rehearsal")
    group.add_argument("--ssh-alias", help="Existing SSH profile restricted to the fixed gateway source_link command")
    parser.add_argument("--technical-public", required=True, help="Public Ed25519 hex from the technical reviewer")
    parser.add_argument("--exchange", type=Path, required=True)
    parser.add_argument("--recorded", action="store_true", help="Replay the approved label inputs without calling AI")
    args = parser.parse_args()
    exchange_io.validate(args.exchange, empty=True)
    if args.ssh_alias:
        flow.check(re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]{0,80}", args.ssh_alias))
        cmd = ["ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
               "-oClearAllForwardings=yes", "-oForwardAgent=no", "-oConnectTimeout=15",
               "-oServerAliveInterval=20", "-oServerAliveCountMax=3", args.ssh_alias]
    else:
        cmd = [sys.executable, "-B", str(Path(__file__).with_name("source_link.py")), str(args.socket)]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as link:
        try:
            run(Channel(link.stdout, link.stdin), args.exchange, args.technical_public, args.recorded)
        except BaseException:
            exchange_io.validate(args.exchange)
            agent.save(args.exchange/"cancel.json", {"cancelled": True})
            raise
        finally:
            link.stdin.close()
            if link.poll() is None:
                link.terminate()


if __name__ == "__main__":
    os.umask(0o077)
    main()
