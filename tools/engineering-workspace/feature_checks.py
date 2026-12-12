"""Bind URL rule proposals and verify the Java product and rule contract offline."""
import ast
import difflib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import candidate
import features


# The only Python executed in the child is this fixed driver and the trusted
# interpreter. Rules and test cases travel as JSON on stdin, never in argv.
_DRIVER = """
import json, sys
sys.path.insert(0, '/work')
from features import run_tests
print(json.dumps(run_tests(*json.load(sys.stdin)), separators=(',', ':')))
"""
_DIGESTS = ("binding", "candidateSha256", "contractSha256", "patchSha256")


def _prefix_rule(source, key, value, prefix):
    """Match one exact conditional. Never replace a substring elsewhere in a rule."""
    if type(source) is not str or not 0 < len(source) <= 512 or not source.isprintable():
        raise ValueError
    quoted = False
    text = source.strip()
    try:
        rule = ast.parse(text, mode="eval").body
    except SyntaxError:
        # Only an exact, explicitly requested phrase without string delimiters.
        if not (key == "message" and text.startswith(value + " if ")
                and re.fullmatch(r"[A-Za-z0-9_-]+(?: [A-Za-z0-9_-]+)+[!.]?", value)):
            raise
        rule = ast.parse(repr(value) + text[len(value):], mode="eval").body
        quoted = True
    if not (isinstance(rule, ast.IfExp) and isinstance(rule.body, ast.Constant)
            and type(rule.body.value) is type(value) and rule.body.value == value):
        raise ValueError
    fallback = rule.orelse
    if key == "minutes":
        if not (isinstance(fallback, ast.Name) and fallback.id == "minutes"):
            raise ValueError
    elif not (isinstance(fallback, ast.Constant) and fallback.value == ""):
        raise ValueError
    match rule.test:
        case ast.Call(func=ast.Attribute(value=ast.Name(id="path"), attr="startswith"),
                      args=[ast.Constant() as literal], keywords=[]):
            pass
        case ast.Call(func=ast.Name(id="startswith"), args=[ast.Name(id="path"), ast.Constant() as literal],
                      keywords=[]):
            pass
        case _:
            raise ValueError
    if literal.value not in (prefix, prefix[1:]):
        raise ValueError
    slash = literal.value != prefix
    literal.value = prefix
    return (ast.unparse(rule) if slash or quoted else source), slash, quoted


def correct(program, prefix, changes):
    """Propose a mechanical correction only. All original tests still have to pass."""
    if (type(prefix) is not str or not re.fullmatch(r"/[A-Za-z0-9_-]{1,32}/?", prefix)
            or type(changes) is not dict or changes.keys() not in ({"minutes"}, {"minutes", "message"})
            or type(changes["minutes"]) is not int or not 1 <= changes["minutes"] <= 1440
            or ("message" in changes and
                (type(changes["message"]) is not str or not 1 <= len(changes["message"]) <= 160))
            or type(program) is not dict or program.get("field") != ""
            or type(program.get("rules")) is not dict or program["rules"].keys() != changes.keys()):
        return None
    fixed = {}
    slash = quoted = False
    try:
        for key, value in changes.items():
            fixed[key], path_fix, quote_fix = _prefix_rule(program["rules"][key], key, value, prefix)
            slash |= path_fix
            quoted |= quote_fix
        if not (slash or quoted):
            return None
        result = features.validate({**program, "rules": fixed})
    except (ValueError, TypeError, SyntaxError, RecursionError, OverflowError):
        return None
    reasons = []
    if slash:
        reasons.append("Restored the leading slash in the requested path prefix.")
    if quoted:
        reasons.append("Quoted the exact creator message.")
    return result, " ".join(reasons)


def _sources(root, proposal):
    files = candidate._read(root, candidate.INPUTS)
    digests = {k: candidate._digest(v) for k, v in files.items()}
    if (digests != proposal["inputs"] or candidate._baseline(files) != proposal["baselineSha256"]
            or files[candidate.FEATURES] != Path(features.__file__).read_bytes()):
        raise ValueError("Feature inputs changed")
    return files


def _patch(program, active=None):
    # This describes a logical rule document, not an instruction to edit the checkout.
    def lines(document):
        body = json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        return body.splitlines(keepends=True)

    before = lines(active) if active else []
    source = "a/shortener-rules.json" if active else "/dev/null"
    return "".join(difflib.unified_diff(before, lines(program), fromfile=source,
                                        tofile="b/shortener-rules.json"))


def plan(root, analysis, q):
    proposal = dict(status="unsupported", criteria=list(analysis.proposed_criteria),
                    questions=list(analysis.questions), plan=[], patch="", program=None,
                    policy=dict(q["preview"]["currentPolicy"]), inputs=dict(q["inputs"]),
                    baselineSha256=q["baseline"], requestSha256=analysis.request_sha256,
                    responseSha256=analysis.response_sha256,
                    architecture="Apply bounded rules on link creation. Destination and access checks remain mandatory.")
    if analysis.requirement_clarity == "ambiguous":
        proposal["status"] = "clarification"
        return proposal
    if (analysis.requirement_clarity != "well-defined" or analysis.engineering_context != "brownfield"
            or not analysis.program or not proposal["criteria"] or proposal["questions"]):
        return proposal
    try:
        program = features.validate(json.loads(analysis.program))
    except (ValueError, TypeError, RecursionError):
        return proposal
    files = _sources(root, proposal)
    active = q.get("inherited")
    if active is not None:
        proposal["activeProgram"] = features.validate(active)
        if features.same_rules(program, active):
            proposal.update(status="unchanged", program=program)
            return proposal
    steps = candidate._generate(files, *candidate.DEFAULTS, False, rules=True)
    if not steps or steps[-1]["id"] != "activate":
        raise ValueError("Invalid rule task order")
    patch = _patch(program, active)
    proposal.update(status="proposed", program=program, patch=patch, plan=steps,
                    candidateSha256=candidate._binding(program),
                    patchSha256=candidate._digest(patch.encode()),
                    contractSha256=candidate._digest(files[candidate.CONTRACT]))
    proposal["binding"] = candidate._binding(proposal)
    return proposal


def _cases(source, program, policy, active):
    # Run as an unprivileged user with a fresh network namespace. No home,
    # account state, checkout, host /proc or inherited environment is exposed.
    if sys.platform != "linux" or os.getuid() == 0:
        return None
    payload = json.dumps([program, policy["minutes"], policy["capacity"], active]).encode()
    with tempfile.TemporaryDirectory() as directory:
        script = Path(directory) / "features.py"
        script.write_bytes(source)
        args = ["/usr/bin/unshare", "--user", "--map-root-user", "--net", "--",
                "/usr/bin/bwrap", "--unshare-pid", "--unshare-uts", "--unshare-ipc",
                "--as-pid-1", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
                "--clearenv", "--size", "1048576", "--tmpfs", "/", "--ro-bind", "/usr", "/usr",
                "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
                "--dir", "/work", "--ro-bind", str(script), "/work/features.py",
                "--remount-ro", "/", "--chdir", "/work", "--",
                "/usr/bin/prlimit", "--as=134217728:134217728", "--cpu=3:3", "--core=0:0",
                "--nofile=32:32", "--nproc=0:0", "--fsize=0:0", "--",
                "/usr/bin/python3", "-I", "-S", "-B", "-c", _DRIVER]
        child = subprocess.run(args, cwd=directory, input=payload, capture_output=True,
                               timeout=7, env={}, close_fds=True)
    if child.returncode or child.stderr or not 0 < len(child.stdout) <= 65536:
        return None
    checks = json.loads(child.stdout)
    if (type(checks) is not list or len(checks) != len(program["tests"]) + 2
            or any(type(c) is not dict or set(c) != {"name", "passed", "expected", "actual"}
                   or type(c["passed"]) is not bool or type(c["name"]) is not str
                   or type(c["expected"]) is not dict or type(c["actual"]) is not dict
                   or c["passed"] != (c["expected"] == c["actual"]) for c in checks)):
        return None
    return checks


def verify(root, plan):
    """A passing receipt requires both isolated checks against the same source bytes."""
    result = {key: plan.get(key) for key in _DIGESTS}
    result.update(status="failed", checks=[], passed=[], steps=[], replanAvailable=False,
                  isolation="Java contract and network-isolated Python rules")
    try:
        if (plan["status"] != "proposed" or not plan["plan"]
                or plan["binding"] != candidate._binding({k: v for k, v in plan.items() if k != "binding"})):
            return result
        program = features.validate(plan["program"])
        active = plan.get("activeProgram")
        files = _sources(root, plan)
        if (features.same_rules(program, active)
                or plan["candidateSha256"] != candidate._binding(program)
                or plan["patch"] != _patch(program, active)
                or plan["patchSha256"] != candidate._digest(plan["patch"].encode())
                or plan["contractSha256"] != candidate._digest(files[candidate.CONTRACT])):
            return result
        status, passed = candidate._sandbox(files, *candidate.DEFAULTS)
        result["steps"] = list(passed)
        if status != "verified" or passed != ["compile", "contract"]:
            if status == "unavailable":
                result["status"] = "unavailable"
            return result
        checks = _cases(files[candidate.FEATURES], program, plan["policy"], active)
        _sources(root, plan)
        if checks is None:
            result["status"] = "unavailable"
            return result
        result["checks"] = checks
        if all(row["passed"] for row in checks):
            result["steps"].append("rules")
            result.update(status="verified", passed=["compile", "contract", "rules"])
        elif active and all(row["passed"] for row in checks[:-1]):
            result["status"] = "unchanged"
    except (OSError, subprocess.TimeoutExpired):
        result["status"] = "unavailable"
    except (ValueError, TypeError, KeyError, RecursionError):
        result["status"] = "failed"
    return result
