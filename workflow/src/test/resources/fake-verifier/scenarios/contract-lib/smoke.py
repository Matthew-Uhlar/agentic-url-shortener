#!/usr/bin/env python3
"""Test double for the pinned smoke script: smoke.py <tree> <out-dir>.
Exits with the number in <root>/smoke-exit (0 pass, 1 failed checks, 2 unavailable), default 0.
Every call appends the tree path to <root>/smoke.log."""
import json, sys
from pathlib import Path

root = Path(__file__).resolve().parents[2]
tree, out = Path(sys.argv[1]), Path(sys.argv[2])
with open(root / "smoke.log", "a") as log:
    log.write(str(tree) + "\n")
code = int((root / "smoke-exit").read_text().strip()) if (root / "smoke-exit").exists() else 0
if out.name.startswith("restored-") and (root / "restored-smoke-exit").is_file():
    code = int((root / "restored-smoke-exit").read_text())
out.mkdir(parents=True, exist_ok=True)
checks = [{"id": "smoke.create", "stage": 0,
           "result": "fail" if code == 1 else "pass", "reason": "fixture failure" if code == 1 else ""}]
receipt = {"schema": 1, "state": {0: "passed", 1: "failed"}.get(code, "blocked"),
           "scenario": sys.argv[3], "answer": sys.argv[4] if len(sys.argv) > 4 else None,
           "isolation": "bwrap", "buildExit": 0, "jarSha256": "a" * 64,
           "stages": dict.fromkeys(("isolation", "build", "moduleTests", "app"), "passed"),
           "moduleTests": {"run": 1, "suites": 1, "failures": 0, "errors": 0, "skipped": 0, "exit": 0},
           "checks": checks}
(out / "smoke.json").write_text(json.dumps(receipt) + "\n")
sys.exit(code)
