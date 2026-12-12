#!/usr/bin/env -S python3 -I
"""Gate for published verifier evidence: do the receipts name the verifier bytes in a checkout?

Usage: check-evidence.py --repo <checkout> <receipt.json | evidence dir> ...

For every receipt (a directory is searched recursively for receipt.json) it recomputes
the sha256 of each `trustedFilesSha256` entry from the working tree at --repo and checks
the required receipt.sha256, checks.json and exported Surefire files. Exit 0 when every digest matches,
1 on any mismatch or missing file, 2 on a usage error or when no receipt was found.
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def receipts(targets):
    for target in targets:
        path = Path(target)
        if path.is_dir():
            yield from sorted(path.rglob("receipt.json"))
        elif path.is_file():
            yield path


def check(receipt_path, repo):
    problems = []
    data = receipt_path.read_bytes()
    sums = receipt_path.with_name("receipt.sha256")
    if not sums.is_file():
        problems.append("receipt.sha256 missing")
    else:
        fields = sums.read_text().split()
        if not fields or fields[0] != hashlib.sha256(data).hexdigest():
            problems.append("receipt.sha256 does not match receipt.json")
    try:
        receipt = json.loads(data)
    except ValueError:
        return ["receipt.json is not JSON"]
    evidence = receipt_path.parent
    checks = evidence / "checks.json"
    if receipt.get("caseCount") or receipt.get("checksSha256") or checks.exists():
        if not checks.is_file() or sha256(checks) != receipt.get("checksSha256"):
            problems.append("checks.json missing or digest differs")
    report_root = evidence / "surefire"
    declared = (receipt.get("moduleTests") or {}).get("reportsSha256", {})
    if receipt.get("stages", {}).get("moduleTests") == "passed" and not declared:
        problems.append("passed module tests require a nonempty report manifest")
    if not isinstance(declared, dict):
        problems.append("invalid module test report manifest")
    else:
        actual = {p.name: sha256(p) for p in report_root.glob("*.xml") if p.is_file()}
        if actual != declared:
            problems.append("surefire reports differ from the receipt manifest")
    trusted = receipt.get("trustedFilesSha256")
    if not isinstance(trusted, dict) or not trusted:
        return problems + ["no trustedFilesSha256 in the receipt"]
    root = repo.resolve()
    for rel, recorded in sorted(trusted.items()):
        path = (root / rel).resolve()
        if root not in path.parents:
            problems.append(f"{rel}: outside the checkout")
        elif not path.is_file():
            problems.append(f"{rel}: missing from the checkout")
        elif sha256(path) != recorded:
            problems.append(f"{rel}: sha256 {sha256(path)[:12]} != recorded {str(recorded)[:12]}")
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("evidence", nargs="+")
    args = parser.parse_args(argv)
    if not args.repo.is_dir():
        print(f"not a directory: {args.repo}", file=sys.stderr)
        return 2
    found, failed = 0, 0
    for path in receipts(args.evidence):
        found += 1
        problems = check(path, args.repo)
        if problems:
            failed += 1
            print(f"MISMATCH {path}")
            for problem in problems:
                print(f"  {problem}")
        else:
            print(f"ok       {path}")
    if not found:
        print("no receipt.json found", file=sys.stderr)
        return 2
    print(f"{found - failed}/{found} receipts match {args.repo}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
