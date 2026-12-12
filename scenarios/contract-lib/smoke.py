#!/usr/bin/env -S python3 -I
"""Post-promotion functional smoke check (parent-owned; run by the workflow's smoke task).

Usage: smoke.py <promoted tree> <output dir> <scenario> [answer]
Builds the promoted shortener exactly as the contract verifiers do (offline Maven, module
tests, bubblewrap sandbox, fail closed), starts it on a fresh PostgreSQL cluster through the
trusted launcher, and exercises the core link flow plus the selected scenario's promoted feature.
Exit 0 passed, 1 failed, 2 blocked. Writes smoke.json (and build/launcher logs) to <output dir>.
"""
import json
import os
import secrets
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve()
LIB_FILES = ("admission.py", "checks.py", "client.py", "containment.py", "db.py", "harness.py",
             "importer.py", "launcher.py", "sandbox.py")


CATALOG = json.loads(HERE.with_name("smoke-profiles.json").read_bytes())


def smoke_list(checks, scenario, answer):
    state = {}

    def create(ctx):
        state["url"] = f"https://example.com/smoke/{secrets.token_hex(6)}?q=1"
        _, link = ctx.create_ok(state["url"], "smoke create")
        checks.expect(isinstance(link.get("code"), str) and link["code"].isalnum(), "no code")
        state["code"] = link["code"]

    def read(ctx):
        checks.expect("code" in state, "depends on smoke.create")
        resp = ctx.client.get(f"/api/links/{state['code']}")
        checks.expect_status(resp, 200, "smoke read")
        checks.expect(checks.body_json(resp, "smoke read").get("url") == state["url"], "url differs")

    def redirect(ctx):
        checks.expect("code" in state, "depends on smoke.create")
        hop = ctx.client.get(f"/{state['code']}")
        checks.expect_status(hop, 302, "smoke redirect")
        checks.expect(hop.header("location") == state["url"], "Location differs")

    available = {check_id: (stage, fn) for check_id, stage, _, fn in checks.CHECKS}
    available.update({"smoke.create": (0, create), "smoke.read": (0, read), "smoke.redirect": (0, redirect)})
    selected = CATALOG["core"] | CATALOG["profiles"][scenario]["" if answer is None else answer]
    result = []
    for name, stage in selected.items():
        actual_stage, fn = available[name]
        if actual_stage != stage:
            raise ValueError(f"incorrect smoke stage for {name}")
        result.append((name, stage, fn))
    return result


def main(argv):
    if len(argv) not in (3, 4):
        print(__doc__, file=sys.stderr)
        return 2
    tree, out = Path(argv[0]).resolve(), Path(argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    os.umask(0o077)
    scenario, answer = argv[2], argv[3] if len(argv) == 4 else None
    if (answer or "") not in CATALOG["profiles"].get(scenario, {}) or answer == "":
        (out / "smoke.json").write_text(json.dumps({"state": "blocked", "reason": "unknown smoke profile"}))
        return 2
    budget = int(os.environ.get("VERIFY_TIMEOUT_SECONDS", "600"))
    receipt = {"schema": 1, "scenario": scenario, "answer": answer, "state": "running", "isolation": "pending",
               "stages": {s: "pending" for s in ("isolation", "build", "moduleTests", "app")}}
    restore = None
    try:
        with tempfile.TemporaryDirectory(prefix="smoke-trusted-") as snapshot:
            extensions = {"protected-links": ("source_checks.py",), "labeled-links": ("label_checks.py",)}
            modules = LIB_FILES + extensions.get(scenario, ())
            for name in modules:
                (Path(snapshot) / name).write_bytes((HERE.parent / name).read_bytes())
            sys.path.insert(0, snapshot)
            import checks
            import harness
            if scenario == "protected-links":
                import source_checks  # Registers the protected redirect check.
            if scenario == "labeled-links":
                import label_checks  # Registers the independent label round trip.
            # The verifier's own interrupt handling: SIGALRM (budget), SIGTERM and SIGINT
            # raise harness.Interrupted from any blocking call, so smoke.json is always
            # written and every sandbox (and the cgroup) is killed on the way out.
            restore = harness.install_interrupts()
            profile = {"scenario": "smoke", "verifier": "smoke",
                       "smokeChecks": smoke_list(checks, scenario, answer)}
            v = harness.Verifier(profile, HERE.parents[2], {}, snapshot, None, out, receipt)
            v.watchdog = harness.Watchdog(budget + harness.WATCHDOG_GRACE)
            signal.alarm(budget)
            try:
                results = v.smoke(tree)
                failed = [r["id"] for r in results if r["result"] != "pass"]
                receipt.update(state="passed" if results and not failed else "failed",
                               checks=results)
            except harness.Outcome as o:
                receipt.update(state="blocked" if o.state == "blocked" else "failed",
                               reason=o.reason)
            except harness.Interrupted as stop:
                receipt.update(state="blocked", reason="smoke time budget exhausted"
                               if str(stop) == "deadline" else "smoke was terminated")
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                receipt.update(state="blocked",
                               reason="smoke could not finish: " + type(error).__name__)
            finally:
                signal.alarm(0)
                v.kill_sandboxes()
                v.close_containment()
                v.watchdog.close()
    finally:
        if restore:
            restore()
        if receipt["state"] == "running":
            receipt.update(state="blocked", reason="smoke stopped before a verdict")
        (out / "smoke.json").write_text(json.dumps(receipt, indent=2, default=str) + "\n")
    print(f"smoke {receipt['state']}: {receipt.get('reason', '')}")
    return {"passed": 0, "failed": 1}.get(receipt["state"], 2)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
