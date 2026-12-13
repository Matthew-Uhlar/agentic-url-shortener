#!/usr/bin/env python3
"""Reconstruct one recorded Spring application, then apply the analytics correction."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
STAGES = {
    "greenfield": ("greenfield-shortener-core/replay", "T1 T2 T3 T4 T5"),
    "brownfield": ("brownfield-click-analytics/replay", "B1 B3 B2 B4 B5"),
    "policy-only": ("ambiguous-safer-links/replay/answers/policy-only", "A1 A2 A3 A4"),
    "policy-and-expiry": ("ambiguous-safer-links/replay/answers/policy-and-expiry", "A1 A5 A2 A3 A4"),
}


def apply(tree, patch):
    subprocess.run(["git", "apply", "--whitespace=error", "-"], cwd=tree, input=patch, check=True)


def replay(tree, stage):
    folder, order = STAGES[stage]
    tasks = ROOT / "scenarios" / folder / "tasks"
    patch = "".join(json.loads((tasks / f"{task}.json").read_bytes())["candidateDiff"]
                    for task in order.split()).encode()
    run = f"ambiguous-{stage}" if stage.startswith("policy-") else stage
    receipt = json.loads((ROOT / "docs/evidence/scenarios-observed" / run / "receipt.json").read_bytes())
    if receipt["state"] != "verified" or hashlib.sha256(patch).hexdigest() != receipt["patchSha256"]:
        raise SystemExit(f"{stage} patch does not match the verified replay")
    apply(tree, patch)
    for path, expected in receipt["admittedFiles"].items():
        if hashlib.sha256((tree / path).read_bytes()).hexdigest() != expected:
            raise SystemExit(f"{stage} output differs from the recorded file {path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("variant", choices=["brownfield", "policy-only", "policy-and-expiry"])
    parser.add_argument("output", type=Path, help="new directory for the corrected source")
    args = parser.parse_args()
    if args.output.exists():
        parser.error(f"output directory already exists: {args.output}")
    with tempfile.TemporaryDirectory() as scratch:
        tree = Path(scratch)
        replay(tree, "greenfield")
        replay(tree, "brownfield")
        if args.variant != "brownfield":
            replay(tree, args.variant)
        apply(tree, (HERE / "analytics.patch").read_bytes())
        if args.variant == "policy-and-expiry":
            apply(tree, (HERE / "expiry-test.patch").read_bytes())
        # Apply the runtime dependency update only after every recorded source hash matched.
        pom = tree / "shortener/pom.xml"
        contents = pom.read_text(encoding="utf-8")
        marker = "<java.version>21</java.version>"
        if contents.count(marker) != 1 or "<tomcat.version>" in contents:
            raise SystemExit("Unexpected Spring properties. Review the embedded server version.")
        pom.write_text(contents.replace(marker, marker + "<tomcat.version>11.0.30</tomcat.version>"),
                       encoding="utf-8")
        # Repository links would be broken in the standalone application.
        contract = Path("docs/shortener/API-CONTRACT.md")
        text = (ROOT / contract).read_text(encoding="utf-8")
        (tree / contract).write_text(re.sub(r"\[([^\]]+)\]\(\.\./[^)]+\)", r"\1", text), encoding="utf-8")
        shutil.copytree(tree, args.output)
    print(f"{args.variant} replay matched. Analytics v2 source written to {args.output}")


if __name__ == "__main__":
    main()
