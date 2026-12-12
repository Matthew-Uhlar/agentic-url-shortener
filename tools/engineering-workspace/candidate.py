"""Reviewable link policy previews. No replay, provider access or promotion.

The authenticated gateway owns run revisions, approval ordering and evidence
storage. Only a trusted caller may supply the approved proposal binding. Neither
model text nor caller-supplied source, paths or commands enter the sandbox.
"""
from dataclasses import asdict
import difflib
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from uuid import UUID

from novel_analysis import Analysis, parse_analysis


LINKS = "engine/src/main/java/demo/ReviewerLinks.java"
DESTINATIONS = "engine/src/main/java/demo/Destinations.java"
ORDER = "workflow/src/main/java/dev/shortener/workflow/TaskOrder.java"
GENERATOR = "tools/engineering-workspace/LinkPlan.java"
CONTRACT = "tools/engineering-workspace/WorkspaceContract.java"
LAUNCHER = "runner/isolation/launcher.py"
COMPILER = "runner/isolation/Compile.java"
ORIGINAL = "this(Clock.systemUTC(), Duration.ofHours(1), 1024);"
DEFAULTS = (60, 1024)
FEATURES = "tools/engineering-workspace/features.py"
INPUTS = (LINKS, DESTINATIONS, ORDER, GENERATOR, CONTRACT, LAUNCHER, COMPILER, FEATURES,
          "tools/engineering-workspace/intent_checks.py",
          "tools/engineering-workspace/server.py", "tools/engineering-workspace/reviewer_ai.py",
          "tools/engineering-workspace/offline_features.py",
          "tools/engineering-workspace/feature_checks.py", "tools/engineering-workspace/WorkspaceProduct.java")
LIFETIME = (r"(?:set|change) (?:the )?(?:default )?(?:shortened url|short link|link) "
            r"(?:lifetime|ttl|expiration) to ([1-9][0-9]{0,3}) (minutes?|hours?)")
EXPIRES = (r"(?:make |have )?(?:new |all new )?(?:short |shortened )?(?:links|urls) "
           r"(?:expire after|expire in|last) ([1-9][0-9]{0,3}) (minutes?|hours?)")
CAPACITY = (r"(?:limit storage|(?:set|change) (?:the )?(?:link |storage )?capacity)"
            r" to ([1-9][0-9]{0,3}) links?")


def _parse(requirement, *, explicit=False, current=DEFAULTS):
    if (type(current) is not tuple or len(current) != 2
            or any(type(n) is not int or not 1 <= n <= limit
                   for n, limit in zip(current, (1440, 2048)))):
        raise ValueError("invalid current link policy")
    if type(requirement) is not str or not 1 <= len(requirement) <= 4000:
        raise ValueError("invalid requirement")
    # Match the whole instruction. Never discard an unsupported trailing clause.
    text = " ".join(requirement.lower().split()).removesuffix(".")
    clauses = text.split(" and ")
    changes = {}
    for clause in clauses:
        lifetime = re.fullmatch(LIFETIME, clause) or re.fullmatch(EXPIRES, clause)
        capacity = re.fullmatch(CAPACITY, clause)
        if lifetime and "minutes" not in changes:
            changes["minutes"] = int(lifetime[1]) * (60 if lifetime[2].startswith("hour") else 1)
        elif capacity and "capacity" not in changes:
            changes["capacity"] = int(capacity[1])
        else:
            return None
    minutes = changes.get("minutes", current[0])
    capacity = changes.get("capacity", current[1])
    if minutes > 1440 or capacity > 2048:
        return None
    if explicit:
        return changes.get("minutes"), changes.get("capacity")
    return minutes, capacity


def clarified(requirement, answer):
    """A single missing value can be supplied without repeating an entire instruction."""
    if type(answer) is not str or not answer.strip():
        raise ValueError("clarification required")
    topic = " ".join(requirement.lower().split()).removesuffix(".")
    allowed = ("set link lifetime", "change link lifetime", "set link ttl", "change link ttl",
               "limit storage", "set capacity", "change capacity")
    if topic in allowed:
        completed = topic + " to " + answer
        if _parse(completed):
            return completed
    # A free-form answer can still be sent for analysis. Only a complete,
    # independently parsed restatement can generate a local change.
    return answer


def _criteria(minutes, capacity):
    return [
        f"Default links have a {minutes}-minute lifetime. The deadline itself counts as expired.",
        f"Store {capacity} links. Refuse one more without evicting an active link.",
        "Preserve canonical HTTPS redirects, HTTP rejection and unknown-code refusal.",
        "Reject corrupt stored destinations and preserve the explicit clock and lifetime constructor.",
    ]


def local_preview(requirement, current):
    """Explain the bounded change without compiling, dispatching or executing anything."""
    policy = _parse(requirement, current=current)
    return {
        "status": "clarification" if not policy else "unchanged" if policy == current else "proposed",
        "currentPolicy": {"minutes": current[0], "capacity": current[1]},
        "policy": {"minutes": policy[0], "capacity": policy[1]} if policy else None,
        "criteria": _criteria(*policy) if policy else [],
        "questions": [] if policy else [
            "What default link lifetime (1–1440 minutes) or capacity (1–2048 links) is needed? "
            "Supply the complete revised requirement, for example: Set link lifetime to 47 minutes "
            "and limit storage to 650 links."],
    }


def local_analysis(requirement, request_digest, *, current=DEFAULTS):
    """Deterministic offline analysis, explicitly distinct from a provider response."""
    preview = local_preview(requirement, current)
    policy = preview["policy"]
    result = dict(schema=1, engineeringContext="brownfield" if policy else "undetermined",
                  requirementClarity="well-defined" if policy else "ambiguous",
                  summary="Change the default in-memory link policy." if policy else
                          "Outside the bounded policy grammar. No candidate generated.",
                  questions=preview["questions"], proposedCriteria=preview["criteria"])
    return parse_analysis(json.dumps(result, sort_keys=True).encode(), request_digest)


def _digest(data):
    return sha256(data).hexdigest()


def _binding(value):
    return _digest(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def _read(root, names):
    root = Path(root).resolve(strict=True)
    files = {}
    for name in names:
        source = root / name
        if (source.resolve(strict=True) != source or not source.is_file()
                or not 0 < source.stat().st_size <= 65536):
            raise ValueError("invalid preview input")
        files[name] = source.read_bytes()
    return files


def _baseline(files):
    return _binding({name: _digest(files[name]) for name in (LINKS, DESTINATIONS)})


def baseline_sha256(root):
    return _baseline(_read(root, (LINKS, DESTINATIONS)))


def preview_inputs(root):
    return {name: _digest(data) for name, data in _read(root, INPUTS).items()}


def current_inputs(root, evidence):
    """An old receipt remains historical if any product or verifier input changes."""
    try:
        plan = evidence["proposal"]
        if plan["status"] != "proposed":
            return evidence["baseline"] == baseline_sha256(root)
        files = _read(root, INPUTS)
        return (plan["inputs"] == {k: _digest(v) for k, v in files.items()}
                and evidence["baseline"] == plan["baselineSha256"] == _baseline(files))
    except (OSError, KeyError, TypeError, ValueError, RuntimeError):
        return False


def _process(args, directory, data=b""):
    return subprocess.run(args, cwd=directory, input=data, capture_output=True, timeout=20,
                          env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})


def _generate(files, minutes, capacity, repair, *, rules=False):
    # Compile only trusted tooling on the host, never a product or candidate.
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        for name in (GENERATOR, ORDER):
            (work / Path(name).name).write_bytes(files[name])
        javac, java = shutil.which("javac"), shutil.which("java")
        if not javac or not java:
            raise ValueError("JDK 21 required for the link planner")
        build = _process([javac, "--release", "21", "-proc:none", "-d", ".",
                          "TaskOrder.java", "LinkPlan.java"], work)
        if build.returncode:
            raise ValueError("link planner unavailable")
        args = [java, "-cp", ".", "LinkPlan", str(minutes), str(capacity)]
        if rules:
            args = [java, "-cp", ".", "LinkPlan", "rules"]
        result = _process(args + (["explicit-deadline"] if repair else []), work)
        if result.returncode:
            raise ValueError("link planning failed")
        lines = result.stdout.decode("ascii").splitlines()
    if rules:
        return [{"id": task, "dependsOn": deps.split(",") if deps else []}
                for task, deps in (line.split("\t") for line in lines)]
    replacement = lines.pop()
    ttl = "Duration.ofHours(1)" if minutes == 60 else f"Duration.ofMinutes({minutes})"
    suffix = ", true" if repair else ""
    if replacement != f"this(Clock.systemUTC(), {ttl}, {capacity}{suffix});":
        raise ValueError("unexpected planner output")
    plan = []
    for line in lines:
        task, dependencies = line.split("\t")
        plan.append({"id": task, "dependsOn": dependencies.split(",") if dependencies else []})
    return plan, replacement


def _prepare(root, run, revision, requirement, analysis, repair_of, current):
    if (type(run) is not UUID or type(revision) is not int or not 1 <= revision <= 2**31 - 1
            or type(analysis) is not Analysis):
        raise ValueError("invalid preview context")
    policy = _parse(requirement, current=current)
    if repair_of is not None and (revision < 2 or not re.fullmatch("[a-f0-9]{64}", repair_of)
                                  or analysis.link_policy):
        raise ValueError("invalid local repair")
    proposal = dict(status="unsupported", plan=[], patch="", binding=None, criteria=[],
                    questions=list(analysis.questions))
    if analysis.requirement_clarity == "ambiguous":
        proposal["status"] = "clarification"
        return proposal, None
    if analysis.link_policy and analysis.engineering_context == "brownfield":
        if current != DEFAULTS:
            raise ValueError("provider scope cannot inherit personal policy")
        interpreted = (analysis.minutes, analysis.capacity)
        # Never silently ignore extra clauses or accept a different model-supplied
        # value. Ask the author for a fresh revision instead of applying a guess.
        if not policy or interpreted != _parse(requirement, explicit=True):
            changes = []
            if analysis.minutes is not None:
                changes.append(f"set link lifetime to {analysis.minutes} minutes")
            if analysis.capacity is not None:
                changes.append(f"limit storage to {analysis.capacity} links")
            question = "Please restate the entire desired change to default link lifetime or storage capacity."
            if changes:
                question += " The model interpreted your request as “" + " and ".join(changes) + "”."
            proposal.update(status="clarification", questions=[question])
            return proposal, None
        policy = tuple(old if new is None else new for old, new in zip(DEFAULTS, interpreted))
    if (not policy or policy == current or analysis.engineering_context != "brownfield"
            or analysis.requirement_clarity != "well-defined"):
        return proposal, None
    files = _read(root, INPUTS)
    source = files[LINKS].decode()
    if (source.count(ORIGINAL) != 1 or "now.plus(ttl)" not in source
            or "links.size() >= capacity" not in source or "Destinations.isCanonical(" not in source):
        raise ValueError("baseline no longer supports this change")
    if policy == DEFAULTS:
        # Returning from a customized demo to launch values still requires the
        # complete independent contract against the original product bytes.
        plan = [{"id": "source", "dependsOn": []}, {"id": "compile", "dependsOn": ["source"]},
                {"id": "contract", "dependsOn": ["compile"]}]
        replacement = ORIGINAL
        architecture = "Verify and reuse the original ReviewerLinks defaults."
    else:
        plan, replacement = _generate(files, *policy, repair=repair_of is not None)
        architecture = ("Change only the default ReviewerLinks constructor. Keep the existing "
                        "expiry queue, capacity check and destination policy unchanged.")
    candidate = source.replace(ORIGINAL, replacement)
    patch = "".join(difflib.unified_diff(source.splitlines(True), candidate.splitlines(True),
                                         fromfile="a/" + LINKS, tofile="b/" + LINKS))
    proposal.update(status="proposed", run=str(run), revision=revision, plan=plan, patch=patch,
                    architecture=architecture,
                    requirementSha256=_digest(requirement.encode()), analysisSha256=_binding(asdict(analysis)),
                    baselineSha256=_baseline(files), candidateSha256=_digest(candidate.encode()),
                    patchSha256=_digest(patch.encode()), criteria=_criteria(*policy),
                    contractSha256=_digest(files[CONTRACT]),
                    inputs={name: _digest(value) for name, value in files.items()},
                    policy={"minutes": policy[0], "capacity": policy[1]})
    if repair_of is not None:
        proposal["repairOf"] = repair_of
        proposal["architecture"] += (
            " Replan once using the explicit deadline constructor to avoid implicit defaults. "
            "The original behavioral contract remains mandatory.")
    proposal["binding"] = _binding(proposal)
    files[LINKS] = candidate.encode()
    return proposal, files


def propose(root, run, revision, requirement, analysis, *, repair_of=None, current=DEFAULTS):
    return _prepare(root, run, revision, requirement, analysis, repair_of, current)[0]


def _sandbox(files, minutes, capacity):
    if sys.platform != "linux" or os.getuid() == 0:
        return "unavailable", []
    passed = []
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        for name in (CONTRACT, LINKS, DESTINATIONS, LAUNCHER, COMPILER):
            (work / Path(name).name).write_bytes(files[name])
        for stage, data in (("compile", b""), ("run", f"{minutes} {capacity}\n".encode())):
            child = _process([sys.executable, "-I", "launcher.py", "--workspace", stage, "."], work, data)
            expected = b"" if stage == "compile" else b"ok " + data
            if child.returncode == 125:
                return "unavailable", passed
            if child.returncode or child.stdout != expected or child.stderr:
                return "failed", passed
            passed.append("compile" if stage == "compile" else "contract")
    return "verified", passed


def verify(root, run, revision, requirement, analysis, approved_binding, *, repair_of=None, current=DEFAULTS):
    """Rebuild from authoritative input, including verifier bytes. Never trust a submitted patch."""
    proposal, files = _prepare(root, run, revision, requirement, analysis, repair_of, current)
    if not files or proposal["binding"] != approved_binding:
        raise ValueError("missing or stale independent contract review")
    try:
        status, passed = _sandbox(files, **proposal["policy"])
    except (OSError, subprocess.TimeoutExpired):
        status, passed = "unavailable", []
    evidence = {k: proposal[k] for k in ("binding", "candidateSha256", "contractSha256", "patchSha256")}
    evidence.update(status=status, passed=passed, isolation="bubblewrap + seccomp")
    evidence["replanAvailable"] = (status == "failed" and passed == ["compile"]
                                   and repair_of is None and bool(proposal["patch"]))
    evidence["evidenceSha256"] = _binding(evidence)
    return evidence
