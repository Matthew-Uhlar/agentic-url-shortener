#!/usr/bin/env python3
"""Regenerate scenario baselines and per-task replay fixtures from the worker's scratch repository.

The implementing worker (a Claude sub-agent) committed each plan task as exactly one commit
whose subject is the task id. This script turns those commits into hand-written replay
fixtures (no provider call was made) and materializes each scenario's baseline tree.

    python3 scenarios/build-fixtures.py /path/to/shortener-work

It is deterministic: running it twice on the same commits produces identical files.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROVENANCE = ("Hand-written replay fixture. The diff is one commit by the implementing worker "
              "(a Claude sub-agent in the scenarios thread), recorded as the model step's output. "
              "Not a recorded provider response; no Anthropic request was made.")

# scenario id -> (baseline ref or None for empty, {answer or None: (branch tip, [task ids in commit order])})
SCENARIOS = {
    "greenfield-shortener-core": (None, {None: ("stage1", ["T1", "T2", "T3", "T4", "T5"])}),
    "brownfield-click-analytics": ("stage1", {None: ("stage2", ["B1", "B3", "B2", "B4", "B5"])}),
    "ambiguous-safer-links": ("stage2", {
        "policy-only": ("stage3-policy-only", ["A1", "A2", "A3", "A4"]),
        "policy-and-expiry": ("stage3-policy-and-expiry", ["A1", "A5", "A2", "A3", "A4"]),
    }),
}


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def commits(repo, base, tip):
    rng = tip if base is None else f"{base}..{tip}"
    out = git(repo, "rev-list", "--reverse", rng).decode().split()
    return {git(repo, "log", "-1", "--format=%s", c).decode().strip(): c for c in out}


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=False) + "\n")


def main(repo):
    repo = Path(repo).resolve()
    for scenario, (base, answers) in SCENARIOS.items():
        sdir = ROOT / scenario
        baseline = sdir / "baseline"
        shutil.rmtree(baseline, ignore_errors=True)
        baseline.mkdir(parents=True)
        if base is None:
            (baseline / ".empty").write_text("Greenfield: the baseline is an empty tree.\n")
        else:
            archive = git(repo, "archive", "--format=tar", base)
            subprocess.run(["tar", "-x", "-C", str(baseline)], input=archive, check=True)
        for answer, (tip, order) in answers.items():
            found = commits(repo, base, tip)
            if list(found) != order:
                sys.exit(f"{scenario}/{answer}: commits {list(found)} != expected {order}")
            tasks = sdir / "replay" / ("tasks" if answer is None else f"answers/{answer}/tasks")
            shutil.rmtree(tasks, ignore_errors=True)
            for task, sha in found.items():
                diff = git(repo, "diff", "--no-color", "--no-ext-diff", "--full-index", f"{sha}^" if task != "T1" else
                           "4b825dc642cb6eb9a060e54bf8d69288fbee4904", sha).decode()
                files = git(repo, "diff", "--name-only", f"{sha}^" if task != "T1" else
                            "4b825dc642cb6eb9a060e54bf8d69288fbee4904", sha).decode().split()
                authored = git(repo, "log", "-1", "--format=%aI", sha).decode().strip()
                write_json(tasks / f"{task}.json", {
                    "mode": "replay-fixture", "fixture": scenario, "taskId": task,
                    "authoredAt": authored,
                    "answer": answer, "model": "hand-written (Claude scenarios thread, implementing sub-agent)",
                    "provenance": PROVENANCE, "files": files, "candidateDiff": diff})
        print(f"{scenario}: baseline={base or 'empty'} answers={[a or 'default' for a in answers]}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/shortener-work")
