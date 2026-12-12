#!/usr/bin/env python3
"""Compare a brownfield scenario's impact prediction with the change that was actually made.

    python3 scenarios/impact-check.py scenarios/brownfield-click-analytics [--receipt RECEIPT.json]

The prediction (replay/impact-prediction.json) was written by a planning agent that saw only
the baseline, the requirement and the API contract. Its digest is pinned in replay/design.json
and checked here, so a prediction edited after the fact is refused.

Actual changes are derived from the task diffs themselves (every `diff --git` header and
rename/copy target), never from a summary field. With --receipt, the verifier's admitted
manifest is used too, and any difference between the two is reported. Every discrepancy is
reported, including documentation. `existingFilesMatch` covers changes to
baseline files and predicted-untouched areas; `newFilesMatch` covers new files; `match` is
true only when both hold.

Ordering: `predictionCommittedAt` is the commit time of the commit that first added the
prediction file (it was pushed to the shared remote then, so the remote's history also
records it); `firstImplementationAuthoredAt` is the earliest worker commit author time of any
task fixture (`authoredAt`). Exit 0 iff the digest matches and the prediction predates the
implementation (`genuinePreEdit`); accuracy is reported in the fields, not the exit status.
"""
import argparse
import fnmatch
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

HEADER = re.compile(r"^diff --git a/(\S+) b/(\S+)$", re.M)


def changed_paths(diff):
    paths = set()
    for a, b in HEADER.findall(diff):
        paths.update({a, b})
    return paths


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario", type=Path)
    ap.add_argument("--receipt", type=Path)
    args = ap.parse_args()
    d = args.scenario
    design = json.loads((d / "replay/design.json").read_text())
    pin = design["codebaseReasoning"]["impactPrediction"]
    raw = (d / "replay" / Path(pin["file"]).name).read_bytes()
    if hashlib.sha256(raw).hexdigest() != pin["sha256"]:
        sys.exit("impact prediction does not match the digest pinned in design.json")
    pred = json.loads(raw)

    touched, authored = set(), []
    for task in sorted((d / "replay/tasks").glob("*.json")):
        fixture = json.loads(task.read_text())
        touched |= changed_paths(fixture["candidateDiff"])
        if fixture.get("authoredAt"):
            authored.append(fixture["authoredAt"])
    report = {"predictionSha256": pin["sha256"], "predictedBy": pred.get("predictedBy")}
    # Ordering: when the prediction first entered Git (it is pushed, so the remote records it
    # too) against the earliest authored implementation commit of any task.
    path = d / "replay" / Path(pin["file"]).name
    frozen = subprocess.run(["git", "log", "--diff-filter=A", "--format=%cI", "--",
                             str(path.relative_to(d))],
                            capture_output=True, text=True, cwd=d).stdout.split()
    report["predictionCommittedAt"] = frozen[-1] if frozen else None
    report["firstImplementationAuthoredAt"] = min(authored) if authored else None
    if frozen and authored:
        from datetime import datetime
        report["predictedBeforeImplementation"] = (datetime.fromisoformat(frozen[-1])
                                                   < datetime.fromisoformat(min(authored)))
    if args.receipt:
        admitted = set(json.loads(args.receipt.read_text()).get("admittedFiles", {}))
        report["diffVersusAdmitted"] = sorted(touched ^ admitted)
        touched |= admitted

    existing = sorted(f for f in touched if (d / "baseline" / f).exists())
    new = sorted(f for f in touched if f not in existing)
    modified_pred = set(pred["predictedFilesModified"])
    packages = [p.rstrip("/") + "/" for p in pred["predictedNewPackages"]]
    new_files_pred = set(pred.get("predictedNewFiles", []))
    untouched = pred["predictedUntouched"]

    report.update({
        "modifiedExisting": existing,
        "modifiedButNotPredicted": [f for f in existing if f not in modified_pred],
        "predictedButNotModified": sorted(modified_pred - set(existing)),
        "newFiles": len(new),
        "newFilesOutsidePredictedPackages": [f for f in new if not any(f.startswith(p) for p in packages)
                                             and f not in new_files_pred],
        "predictedNewFilesNotCreated": sorted(new_files_pred - set(new)),
        "predictedUntouchedButChanged": sorted(f for f in touched if any(fnmatch.fnmatch(f, g) for g in untouched)),
    })
    report["existingFilesMatch"] = not (report["modifiedButNotPredicted"] or report["predictedButNotModified"]
                                        or report["predictedUntouchedButChanged"]
                                        or report.get("diffVersusAdmitted"))
    report["newFilesMatch"] = not (report["newFilesOutsidePredictedPackages"]
                                   or report["predictedNewFilesNotCreated"])
    # The overall verdict counts every discrepancy, including new files named differently.
    report["match"] = report["existingFilesMatch"] and report["newFilesMatch"]
    # Exit status answers "was this a genuine pre-edit prediction?" (pinned digest, committed
    # before any implementation commit was authored). Accuracy is reported, never hidden, in
    # existingFilesMatch / newFilesMatch / match and the discrepancy lists above.
    report["genuinePreEdit"] = report.get("predictedBeforeImplementation") is True
    print(json.dumps(report, indent=2))
    return 0 if report["genuinePreEdit"] else 1


if __name__ == "__main__":
    sys.exit(main())
