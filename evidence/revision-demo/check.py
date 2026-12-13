"""Read a fixed local evidence set. No network, model, build, or approval actions."""
from base64 import b64decode
from hashlib import sha256
import json
from pathlib import Path

try:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
except ImportError:
    Ed25519PublicKey = None

HERE = Path(__file__).resolve().parent
FIELDS = ("briefSha256", "planSha256", "requirementSha256", "patchSha256",
          "candidateSha256", "evidenceSha256", "candidateCommit")


def require(condition, label):
    if not condition:
        raise ValueError("Inconsistent evidence for " + label)


def read(name):
    return json.loads((HERE / name).read_bytes())


def digest(data):
    return sha256(data).hexdigest()


def canonical(data):
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def decisions(record):
    trace, keys = record["trace"], record["reviewKeys"]
    binding = trace["binding"]
    require(trace["demoMode"] and len(set(keys.values())) == 2, "demo keys")
    roles = {"AWAITING_TECHNICAL_REVIEW": [], "AWAITING_OWNER_APPROVAL": ["TECHNICAL"],
             "APPROVED": ["TECHNICAL", "OWNER"], "PROMOTED": ["TECHNICAL", "OWNER"]}
    require([a["role"] for a in trace["approvals"]] == roles[trace["state"]], "roles")
    for approval in trace["approvals"]:
        role = approval["role"]
        who = {"TECHNICAL": "codex", "OWNER": "owner"}[role]
        require(approval["approver"] == who and approval["decision"] == "APPROVE"
                and trace["planRevision"] == binding["planRevision"] == approval["plan_revision"], "decision")
        for src, dst in (("candidate_commit", "candidateCommit"), ("patch_sha256", "patchSha256"),
                         ("candidate_sha256", "candidateSha256"), ("requirement_sha256", "requirementSha256"),
                         ("evidence_sha256", "evidenceSha256")):
            require(approval[src] == binding[dst], dst)
        fields = ["shortener-isolated-review-v1", trace["run"], trace["scenario"], role,
                  who, "APPROVE", str(trace["planRevision"])] + [binding[f] for f in FIELDS]
        kind, encoded = approval["provenance"].split(":")
        signature = b64decode(encoded, validate=True)
        require(kind == "signed-demo-v1" and len(signature) == 64, "signature format")
        if Ed25519PublicKey:
            key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(keys[role.lower()]))
            key.verify(signature, ("\n".join(fields) + "\n").encode())
    if trace["state"] == "PROMOTED":
        require(trace["promotion"]["candidate_commit"] == binding["candidateCommit"], "promotion")
        require(all(t["status"] == "SUCCEEDED" for t in trace["tasks"]), "completion")
        require(any(t["key"] == "smoke" and t["details"]["smokeSha256"] for t in trace["tasks"]), "smoke")
    else:
        require(not trace["promotion"], "promotion gate")


def proposal(name, summary):
    record = read(name + "/record.json")
    brief, plan, trace = record["brief"], record["plan"], record["trace"]
    binding, generation = trace["binding"], record["calls"][-1]
    require(trace["state"] == summary["checkpoint"], name)
    require(digest(canonical(brief)) == binding["briefSha256"] == plan["briefSha256"], "brief")
    require(digest(canonical(plan)) == binding["planSha256"], "plan")
    require(digest(brief["contract"].encode()) == binding["requirementSha256"], "contract")
    require(digest((HERE / name / "candidate.patch").read_bytes())
            == binding["patchSha256"] == summary["patchSha256"], "patch")
    require(record["criteria"] == brief["criteria"] and record["request"] == brief["request"], "scope")
    require(record["answers"] == [[d["question"], d["answer"]] for d in brief["decisions"]], "answers")
    require(generation["phase"] == "generate" and generation["requestSha256"] == summary["requestSha256"]
            and generation["responseSha256"] == plan["responseSha256"] == record["responseSha256"]
            == summary["responseSha256"], "generation")
    require({t["id"]: t["dependsOn"] for t in plan["tasks"]}
            == {"preview": [], "tests": ["preview"], "docs": ["preview"]}, "dependencies")
    test = next(t for t in trace["tasks"] if t["key"] == "test")
    require(test["status"] == "SUCCEEDED" and test["details"]["verdict"] == "verified"
            and test["details"]["patchSha256"] == binding["patchSha256"]
            and summary["compatibilityPassed"] == record["checks"]["passed"]
            == record["checks"]["total"] == test["details"]["caseCount"] == 30, "checks")
    if "verification" in summary:
        report = summary["verification"]
        require(report["receiptSha256"] == test["details"]["evidenceSha256"]
                and report["candidateSha256"] == binding["candidateSha256"]
                and report["patchSha256"] == binding["patchSha256"], "receipt references")
    decisions(record)
    print(name, trace["state"], "30/30 compatibility checks recorded")
    return record


def paths(record):
    return sorted(path for t in record["plan"]["tasks"] for path in t["targetPaths"])


def main():
    data = read("generation-comparison.json")
    summaries = data["proposals"]
    first, again, last = [proposal(k, summaries[k]) for k in ("revision-1", "repeat", "revision-2")]
    require(first["calls"][:-1] == again["calls"][:-1] and first["brief"] == again["brief"]
            and first["calls"][-1]["requestSha256"] == again["calls"][-1]["requestSha256"]
            and first["responseSha256"] != again["responseSha256"]
            and first["trace"]["binding"]["patchSha256"] != again["trace"]["binding"]["patchSha256"]
            and paths(first) == paths(again) == paths(last), "repeat comparison")
    require(len(first["calls"]) + 1 + len(last["calls"]) == data["modelTurns"]
            == sum(item["newTurns"] for item in summaries.values()) == 8, "turn count")
    stop = read("revision-1/superseded.json")
    prior = stop["previous"]
    require(stop["state"] == "STOPPED" and prior == last["brief"]["supersedes"]
            and prior["recordSha256"] == digest(canonical(first))
            and prior["evidenceSha256"] == first["trace"]["binding"]["evidenceSha256"]
            and prior["run"] == first["trace"]["run"] != last["trace"]["run"]
            and prior["approvals"] == [a["role"] for a in first["trace"]["approvals"]] == ["TECHNICAL"]
            and prior["paths"] == paths(first) and prior["criteria"] == first["criteria"] != last["criteria"]
            and stop["nextRequestSha256"] == digest(canonical(last["request"])), "replacement link")
    independent = data["independentRerun"]
    primary = summaries["revision-2"]["verification"]
    require(independent["testSha256"] == digest((HERE / "ReviewerHostnamePreviewTest.java").read_bytes())
            and all(independent[k] == primary[k] for k in ("patchSha256", "candidateSha256"))
            and independent["moduleTests"]["run"] - primary["moduleTests"]["run"]
            == len(independent["additionalTests"]) == 9, "independent comparison")
    for report, count in [(summaries["revision-1"]["verification"], 150), (primary, 154), (independent, 163)]:
        require(report["compatibilityPassed"] == 30 and report["moduleTests"]
                == {"run": count, "errors": 0, "failures": 0, "skipped": 0}, "reported totals")
    print("PASS | same prompt, different patches | retired first scope linked to revision 2")
    print("Demo signatures verified." if Ed25519PublicKey else
          "Signatures skipped. Install cryptography for Ed25519 verification.")


if __name__ == "__main__":
    main()
