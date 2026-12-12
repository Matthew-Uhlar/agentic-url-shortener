#!/usr/bin/env python3
"""Concatenate task diffs in order into one proposal.json for a contract verifier (manual runs).

Usage: make-proposal.py <scenario id> <tasks dir> <T1,T2,...> <out.json> [--answer <answer>]

Writes fixture, candidateDiff and requirementSha256 (sha256 of the scenario's requirement
file, as scenario.json names it). With --answer (clarified scenarios) also answer and
revisedRequirementSha256 = sha256 of <replayByAnswer[answer]>/requirements.json: the
digests admission compares against the trusted scenario data.
"""
import argparse
import hashlib
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scenario")
    parser.add_argument("tasks", type=pathlib.Path)
    parser.add_argument("order")
    parser.add_argument("out", type=pathlib.Path)
    parser.add_argument("--answer", default=None)
    args = parser.parse_args()
    home = ROOT / "scenarios" / args.scenario
    scenario = json.loads((home / "scenario.json").read_text())
    sha = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
    diff = "".join(json.loads((args.tasks / f"{t}.json").read_text())["candidateDiff"]
                   for t in args.order.split(","))
    record = {"fixture": args.scenario,
              "requirementSha256": sha(home / scenario.get("requirement", "requirement.md"))}
    if args.answer is not None:
        answers = scenario.get("replayByAnswer") or {}
        if args.answer not in answers:
            parser.error(f"{args.scenario} has no answer {args.answer!r}")
        record.update(answer=args.answer,
                      revisedRequirementSha256=sha(home / answers[args.answer] /
                                                   "requirements.json"))
    record["candidateDiff"] = diff
    args.out.write_text(json.dumps(record))


if __name__ == "__main__":
    main()
