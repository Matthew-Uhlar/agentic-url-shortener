"""Submit a sealed model response to a dedicated, signed, isolated verification run.

The exchange directory contains public keys, a reviewed model response and the two
detached decisions. No signing key or AI credentials belong on this worker.
"""
import argparse
import json
import os
from pathlib import Path
import re
import time
import uuid

from engine_bridge import Workspace, UUID, binding_args, public_trace, now
import source_agent
import source_exchange as exchange_io
from source_flow import check, encoded, materialize, previous_scope, sha, text


def save(path, contents):
    temp = path.with_name(str(uuid.uuid4()) + ".tmp")
    with temp.open("xb") as output:
        output.write(contents)
    os.replace(temp, path)


def run(exchange, home, *, replacement=None):
    exchange_io.validate(exchange)
    check({p.name for p in exchange.iterdir()} == {"candidate.json", "reviewers.json"})
    bundle = source_agent.read_candidate(exchange / "candidate.json")
    brief = bundle["brief"]
    keys = exchange_io.read_json(exchange / "reviewers.json", 4096)
    check(set(keys) == {"owner", "technical"} and len(set(keys.values())) == 2
          and all(re.fullmatch("[0-9a-f]{64}", value) for value in keys.values()), "Two distinct review keys required.")
    if replacement:
        ws, deadline, prior, expected_request, expected_keys = replacement
        exchange_io.available(exchange, deadline)
        check(brief.get("supersedes") == prior and sha(encoded(brief["request"])) == expected_request
              and keys == expected_keys and not bundle.get("rehearsal")
              and prior["turns"] + len(bundle["calls"]) <= 26
              and prior["answers"] + len(brief["decisions"]) <= 24)
        remaining = int(deadline - time.monotonic())
        check(remaining > 0)
        ws.env["WORKFLOW_RUN_DEADLINE_SECONDS"] = str(remaining)
    else:
        check("supersedes" not in brief)
        ws = Workspace(source_agent.ROOT, home, enable_engine=True)
        started = time.monotonic()
    key = str(uuid.uuid4())
    (ws.home / key).mkdir(mode=0o700)
    dest = ws.location(key) / "scenario"
    plan = materialize(ws.root, dest, brief, bundle["response"])
    spec = json.loads((dest / "scenario.json").read_bytes())
    spec["proposal"].update(technicalKey=keys["technical"], ownerKey=keys["owner"])
    save(dest / "scenario.json", encoded(spec))
    check(not os.path.lexists(exchange/"cancel.json"))
    result = ws.cli(key, ["submit", "--scenario", str(dest)])
    run_id = result.get("run")
    check(isinstance(run_id, str) and UUID.fullmatch(run_id) and result.get("demoMode") is True,
          "Missing isolated run confirmation.")
    record = {"id": key, "run": run_id, "createdAt": now(), "journal": [],
              "intake": {"profile": spec["id"], "mode": "source", "source": "operator-model",
                         "briefSha256": plan["briefSha256"]}}
    ws.save(record)
    print("Submitted", run_id, flush=True)
    if replacement:
        exchange_io.available(exchange, deadline)
    check(not os.path.lexists(exchange/"cancel.json"))
    ws.cli(key, ["run", "--run", run_id], timeout=1250)
    receipt = {"schema": 1, "brief": brief, "plan": plan, "request": brief["request"], "scope": brief["summary"],
               "answers": [[d["question"], d["answer"]] for d in brief["decisions"]],
               "criteria": brief["criteria"], "reviewKeys": keys, "model": brief["model"],
               "method": "Fresh operator model response, independently verified in an isolated PostgreSQL workflow.",
               "calls": bundle["calls"], "responseSha256": plan["responseSha256"], "refusals": [],
               "limitations": ["The isolated Git target has no connection to the hosted shortener.",
                               "Demo keys prove possession for this run. They do not identify production reviewers.",
                               "Operator-reported inference metadata is separate from the worker's verification evidence."]}

    if bundle.get("rehearsal") is True:
        receipt["method"] = "Recorded model output rechecked by a fresh isolated worker. No inference in this run."
        receipt["limitations"].append("The original model calls predate this rehearsal. Review decisions are new.")

    def checkpoint(expected, *, publish=True):
        raw = ws.trace(key)
        print("Checkpoint", raw["state"], flush=True)
        if raw["state"] != expected:
            for task in raw["tasks"]:
                if task["status"] not in ("PENDING", "SUCCEEDED"):
                    print(task["key"], task["status"], str(task.get("error", ""))[:200],
                          str(task.get("output", ""))[:380], flush=True)
            for file in ws.location(key).rglob("receipt.json"):
                info = json.loads(file.read_bytes())
                print("Check result", info.get("state"), str(info.get("reason"))[:320], flush=True)
            raise ValueError("Unexpected workflow state. No approval inferred.")
        trace = public_trace(raw)
        trace["binding"].update(briefSha256=plan["briefSha256"], planSha256=spec["proposal"]["planSha256"])
        for task in trace["tasks"]:
            if task["key"] in ("requirements", "design", "plan"):
                task.pop("details", None)
        verification = next(t for t in trace["tasks"] if t["key"] == "test")
        details = verification["details"]
        check(details["verdict"] == "verified" and verification["status"] == "SUCCEEDED")
        receipt.update(trace=trace, checks={"passed": details["caseCount"], "total": details["caseCount"]})
        if publish:
            save(exchange / "record.json", encoded(receipt))
        return trace["binding"]

    binding = checkpoint("AWAITING_TECHNICAL_REVIEW")
    patch = ws.patch(key).encode()
    check(sha(patch) == binding["patchSha256"])
    save(exchange / "candidate.patch", patch)
    if not replacement:
        deadline = time.monotonic() + 1100

    def supersede():
        check(not replacement and not bundle.get("rehearsal"))
        change = exchange_io.read_json(exchange / "revise.json", 16000)
        prior = previous_scope(receipt)
        request = text(change["request"], 2000)
        check(request != brief["request"] and change == {"request": request, "previousSha256": prior["recordSha256"]})
        digest = sha(encoded(request))
        exchange_io.available(exchange, deadline)
        result = ws.cli(key, ["supersede", "--run", run_id, "--next-request-sha256", digest, *binding_args(binding)])
        check(result.get("accepted") is True and result["state"] == "STOPPED" and result["run"] == run_id)
        # The original run's immutable inputs and approvals stay in its own journal.
        # Never grant a fresh worker or review budget for the replacement.
        end = min(deadline, started + int(ws.env["WORKFLOW_RUN_DEADLINE_SECONDS"]))
        attempts = int(ws.env["WORKFLOW_RUN_MAX_ATTEMPTS"]) - len(receipt["trace"]["attempts"])
        check(attempts > 0)
        ws.env["WORKFLOW_RUN_MAX_ATTEMPTS"] = str(attempts)
        save(exchange / "superseded.json", encoded({"previous": prior, "state": "STOPPED", "nextRequestSha256": digest}))
        target = exchange / "revision-2"
        while not (target / "candidate.json").is_file():
            exchange_io.available(exchange, end)
            time.sleep(1)
        run(target, home, replacement=(ws, end, prior, digest, keys))

    def wait(path):
        while not path.is_file():
            exchange_io.available(exchange, deadline)
            if path.name in ("owner.json", "promote.json") and os.path.lexists(exchange / "revise.json"):
                supersede()
                return None
            time.sleep(1)
        check(not os.path.lexists(exchange / "revise.json"), "Conflicting review instructions.")
        value = exchange_io.read_json(path, 4096)
        check(type(value) is dict)
        exchange_io.available(exchange, deadline)
        return value

    def decision(role, name, action, signature, seen):
        return ws.cli(key, ["approve", "--run", run_id, "--role", role, "--as", name, "--decision", action,
                            "--signature", signature, *binding_args(seen)])

    for role, name, state in (("technical", "codex", "AWAITING_OWNER_APPROVAL"), ("owner", "owner", "APPROVED")):
        refused = decision(role, name, "approve", "invalid", binding)
        check(ws.engine_outcome(refused) is False, "Invalid signature accepted.")
        receipt["refusals"].append(role + " invalid signature")
        checkpoint("AWAITING_TECHNICAL_REVIEW" if role == "technical" else "AWAITING_OWNER_APPROVAL")
        reply = wait(exchange / (role + ".json"))
        if reply is None:
            return
        action, signature = reply["decision"], reply["signature"]
        check(action in ("approve", "reject") and re.fullmatch("[A-Za-z0-9+/]{86}==", signature))
        stale = decision(role, name, action, signature, dict(binding, evidenceSha256="0"*64))
        check(ws.engine_outcome(stale) is False, "Stale evidence accepted.")
        receipt["refusals"].append(role + " stale evidence")
        exchange_io.available(exchange, deadline)
        check(ws.engine_outcome(decision(role, name, action, signature, binding)) is True, "Decision refused.")
        if action == "reject":
            checkpoint("REJECTED")
            return
        check(checkpoint(state, publish=role == "owner") == binding, "Review inputs changed.")

    promotion = wait(exchange / "promote.json")
    if promotion is None:
        return
    check(promotion == {"run": run_id, "evidenceSha256": binding["evidenceSha256"]})
    exchange_io.available(exchange, deadline)
    ws.cli(key, ["promote", "--run", run_id, *binding_args(binding)], timeout=1250)
    check(checkpoint("PROMOTED") == binding)
    print("PASS verified isolated promotion", flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exchange", type=Path)
    parser.add_argument("home", type=Path)
    parser.add_argument("--await-candidate", action="store_true", help="Wait for a single private operator handoff")
    arguments = parser.parse_args()
    exchange = arguments.exchange
    exchange_io.validate(exchange, empty=arguments.await_candidate)
    if arguments.await_candidate:
        deadline = time.monotonic() + 1800
        while not (exchange / "candidate.json").is_file():
            exchange_io.available(exchange, deadline)
            time.sleep(1)
        exchange_io.available(exchange, deadline)
    try:
        run(exchange, arguments.home)
    except Exception:
        save(exchange / "failed.json", encoded({"failed": True}))
        raise
