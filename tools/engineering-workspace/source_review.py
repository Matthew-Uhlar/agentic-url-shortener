"""Offline decisions for one isolated run. Keep each signing key with its reviewer."""
import argparse
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from uuid import UUID


def require(ok):
    if not ok:
        raise ValueError("Invalid review input or mismatched approval binding.")


def message(record, role, decision):
    t = record["trace"]
    b = t["binding"]
    require(role in ("technical", "owner") and decision in ("approve", "reject") and t["demoMode"] is True)
    require(str(UUID(t["run"])) == t["run"] and re.fullmatch("[a-z0-9-]{1,80}", t["scenario"]))
    require(type(t["planRevision"]) is int and t["planRevision"] == b["planRevision"])
    digests = [b[k] for k in ("briefSha256", "planSha256", "requirementSha256", "patchSha256",
                              "candidateSha256", "evidenceSha256")]
    require(all(re.fullmatch("[a-f0-9]{64}", s) for s in digests) and re.fullmatch("[a-f0-9]{40}", b["candidateCommit"]))
    actor = "codex" if role == "technical" else "owner"
    return ("\n".join(["shortener-isolated-review-v1", t["run"], t["scenario"], role.upper(), actor,
                       decision.upper(), str(t["planRevision"]), *digests, b["candidateCommit"]]) + "\n").encode()


def verify_inputs(record):
    """Check the displayed answers, criteria and model response against signed digests."""
    def digest(obj):
        value = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        return sha256(value.encode()).hexdigest()

    brief, plan = record["brief"], record["plan"]
    binding = record["trace"]["binding"]
    require(digest(brief) == binding["briefSha256"] == plan["briefSha256"])
    require(digest(plan) == binding["planSha256"])
    require(sha256(brief["contract"].encode()).hexdigest() == binding["requirementSha256"])
    require(plan["responseSha256"] == record["responseSha256"] == record["calls"][-1]["responseSha256"])
    require(brief["mode"] == "operator" and not brief["questions"] and record["calls"][-1]["phase"] == "generate")
    require(record["answers"] == [[row["question"], row["answer"]] for row in brief["decisions"]])
    require(brief["summary"] == record["scope"] and brief["request"] == record["request"])
    require(brief["criteria"] == record["criteria"] and brief["model"] == record["model"])


def verify_decisions(record, patch, expected_roles, *, rejected=False):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    t = record["trace"]
    verify_inputs(record)
    keys = record["reviewKeys"]
    require(keys["technical"] != keys["owner"] and sha256(patch).hexdigest() == t["binding"]["patchSha256"])
    require([a["role"] for a in t["approvals"]] == expected_roles)
    for row in t["approvals"]:
        role = row["role"].lower()
        decision = "reject" if rejected and row["role"] == expected_roles[-1] else "approve"
        require(row["approver"] == ("codex" if role == "technical" else "owner"))
        require(re.fullmatch(r"signed-demo-v1:[A-Za-z0-9+/]{86}==", row["provenance"]) and row["decision"] == decision.upper())
        require(all(row[key] == t["binding"][field] for key, field in [
            ("plan_revision", "planRevision"), ("requirement_sha256", "requirementSha256"),
            ("patch_sha256", "patchSha256"), ("candidate_sha256", "candidateSha256"),
            ("evidence_sha256", "evidenceSha256"), ("candidate_commit", "candidateCommit")]))
        proof = base64.b64decode(row["provenance"].split(":")[1], validate=True)
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(keys[role])).verify(proof, message(record, role, decision))


def verify(record, patch):
    t = record["trace"]
    if t["state"] == "REJECTED":
        require(not t["promotion"] and len(t["approvals"]) in (1, 2))
        roles = ["TECHNICAL", "OWNER"][:len(t["approvals"])]
        verify_decisions(record, patch, roles, rejected=True)
        return
    require(t["state"] in ("AWAITING_OWNER_APPROVAL", "PROMOTED"))
    pending = t["state"] == "AWAITING_OWNER_APPROVAL"
    verify_decisions(record, patch, ["TECHNICAL"] if pending else ["TECHNICAL", "OWNER"])
    if pending:
        require(not t["promotion"] and {x["key"]: x["status"] for x in t["tasks"] if x["status"] != "SUCCEEDED"}
                == {"promote": "PENDING", "smoke": "PENDING"})
    else:
        require(t["promotion"]["candidate_commit"] == t["binding"]["candidateCommit"]
            and not t["promotion"].get("rolled_back_at"))
        require(all(x["status"] == "SUCCEEDED" for x in t["tasks"]))
    tasks = {x["key"]: x for x in t["tasks"]}
    require(len(tasks) == len(t["tasks"]) and {"requirements", "plan", "integrate", "test", "release",
            "promote", "smoke"} <= tasks.keys())
    require(tasks["test"]["details"]["verdict"] == "verified")
    if not pending:
        require(tasks["smoke"]["details"]["smokeSha256"])
    require(tasks["test"]["details"]["caseCount"] == record["checks"]["total"] == record["checks"]["passed"])


def main():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, PublicFormat, NoEncryption
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["keygen", "sign", "verify"])
    parser.add_argument("--key", type=Path)
    parser.add_argument("--record", type=Path)
    parser.add_argument("--patch", type=Path)
    parser.add_argument("--role", choices=["technical", "owner"])
    parser.add_argument("--decision", choices=["approve", "reject"])
    parser.add_argument("--evidence", help="Full SHA-256 of the reviewed evidence")
    args = parser.parse_args()
    if args.action == "keygen":
        require(args.key and not args.key.resolve().is_relative_to(Path(__file__).resolve().parents[2]))
        key = Ed25519PrivateKey.generate()
        with args.key.open("xb") as stream:
            stream.write(key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption()))
        print(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex())
        return
    record = json.loads(args.record.read_bytes())
    patch = args.patch.read_bytes()
    if args.action == "verify":
        verify(record, patch)
        if record["trace"]["state"] == "PROMOTED":
            print("Both review signatures, patch, tested candidate and isolated promotion match.")
        elif record["trace"]["state"] == "REJECTED":
            print("Signed rejection and tested patch match. No promotion.")
        else:
            print("Technical signature and tested patch match. Owner review pending. No promotion.")
        return
    t = record["trace"]
    require(t["state"] == {"technical":"AWAITING_TECHNICAL_REVIEW", "owner":"AWAITING_OWNER_APPROVAL"}[args.role])
    require(t["binding"]["evidenceSha256"] == args.evidence and t["binding"]["patchSha256"] == sha256(patch).hexdigest())
    verify_decisions(record, patch, ["TECHNICAL"] if args.role == "owner" else [])
    key = Ed25519PrivateKey.from_private_bytes(args.key.read_bytes())
    require(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex() == record["reviewKeys"][args.role])
    print(base64.b64encode(key.sign(message(record, args.role, args.decision))).decode())


if __name__ == "__main__":
    os.umask(0o077)
    main()
