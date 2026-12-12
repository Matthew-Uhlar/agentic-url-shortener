"""Trusted parent for the short-code contract. Run it as: python3 -I run_contract.py [options] ShortCode.java

The candidate runs in a child JVM. This process builds the cases, computes every expected verdict
itself and accepts only a transcript that carries this run's nonce and the right verdict for every
case, in this run's shuffled order. Output, exit codes or "PASS" lines from the child never decide.
"""
import argparse
import hashlib
import json
import os
import random
import resource
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

HARNESS = Path(__file__).with_name("ContractHarness.java")
MAX_SOURCE = 32 * 1024
MAX_OUTPUT = 1024 * 1024
CHILD_ENV = {"PATH": "/usr/bin:/bin"}  # Nothing inherited: no API keys, proxies or JAVA_TOOL_OPTIONS.
ALNUM = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789")


def cases():
    """The 1,040 synthetic inputs: fixed valid and invalid examples, then every ASCII char at every position."""
    fixed = ["00000000", "ZZZZZZZZ", "aZ0mN9x1", "abcdefgh", None, "", "       x", "1234567", "123456789",
             "abc.defg", "abc/defg", "abc\tdefg", "abc\ndefg", "é2345678", "１２３４５６７８", "A" * 4096]
    varied = ["Az123456"[:index] + chr(ch) + "Az123456"[index + 1:] for index in range(8) for ch in range(128)]
    return fixed + varied


def expected(code):
    return code is not None and len(code) == 8 and all(ch in ALNUM for ch in code)


def limit_child():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (16 * 1024 * 1024, 16 * 1024 * 1024))


def run(argv, cwd, timeout, stdin=None):
    """Run a child in its own session with a scrubbed environment; kill the whole group afterwards."""
    with open(cwd / "stdout", "w+b") as out, open(cwd / "stderr", "w+b") as err:
        child = subprocess.Popen(argv, cwd=cwd, env=CHILD_ENV, stdin=stdin or subprocess.DEVNULL, stdout=out,
                                 stderr=err, start_new_session=True, preexec_fn=limit_child)
        try:
            code = child.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()
        out.seek(0)
        err.seek(0)
        return code, out.read(MAX_OUTPUT + 1), err.read(4096)


def fail(reason, stderr=b""):
    print("FAIL", reason)
    if stderr:
        print(stderr.decode("utf-8", "replace").rstrip()[-2000:], file=sys.stderr)
    return 1


def main():
    parser = argparse.ArgumentParser(description="Judge an untrusted ShortCode.java against the contract.")
    parser.add_argument("source", type=Path)
    parser.add_argument("--sha256", help="refuse to run unless the source has this SHA-256 (from check-candidate)")
    parser.add_argument("--verdict", type=Path, help="verdict.json from check-candidate; its contentSha256 must match")
    parser.add_argument("--timeout", type=float, default=20.0, help="seconds before the child JVM is killed")
    args = parser.parse_args()
    with args.source.open("rb") as stream:
        source = stream.read(MAX_SOURCE + 1)
    digest = hashlib.sha256(source).hexdigest()
    result = judge(args, source, digest)
    print(json.dumps({"contract": "short-code-v1", "passed": result == 0, "cases": len(cases()),
                      "contentSha256": digest, "harnessSha256": hashlib.sha256(HARNESS.read_bytes()).hexdigest()}))
    return result


def judge(args, source, digest):
    java = shutil.which("java")
    if not java:
        return fail("java not found")
    if len(source) > MAX_SOURCE:
        return fail("source is too large")
    if args.sha256 is not None and digest != args.sha256.lower():
        return fail("source does not match the vetted SHA-256")
    if args.verdict is not None:
        try:
            verdict = json.loads(args.verdict.read_text(encoding="utf-8"))
            bound = verdict["schema"] == 1 and verdict["accepted"] is True and verdict["contentSha256"] == digest
        except (OSError, ValueError, KeyError, TypeError):
            bound = False
        if not bound:
            return fail("source does not match an accepted verdict's contentSha256")

    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        for name in ("harness", "candidate", "src"):
            (work / name).mkdir()
        (work / "src" / "ShortCode.java").write_bytes(source)  # Compile our own copy, never the caller's path.
        javac = [java, "-XX:-UsePerfData", "-m", "jdk.compiler/com.sun.tools.javac.Main", "-proc:none",
                 "-implicit:none", "--release", "21", "-encoding", "UTF-8"]
        code, _, err = run(javac + ["-d", str(work / "harness"), str(HARNESS)], work, 120)
        if code != 0:
            return fail("trusted harness did not compile", err)
        code, _, err = run(javac + ["-cp", str(work / "candidate"), "-d", str(work / "candidate"),
                                    str(work / "src" / "ShortCode.java")], work, 120)
        if code != 0:
            return fail("candidate did not compile" if code is not None else "candidate compilation timed out", err)

        nonce = secrets.token_hex(16)
        order = list(enumerate(cases()))
        random.SystemRandom().shuffle(order)
        request = [nonce, str(len(order))]
        transcript = [f"BEGIN {nonce}"]
        for index, code_input in order:
            request.append(f"{index} N" if code_input is None else f"{index} S {code_input.encode().hex()}")
            transcript.append(f"{index} {'T' if expected(code_input) else 'F'}")
        transcript.append(f"END {nonce} {len(order)}")
        (work / "stdin").write_text("\n".join(request) + "\n", encoding="ascii")

        # Harness classes come first on the class path, so candidate classes cannot shadow them.
        argv = [java, "-XX:-UsePerfData", "-Xmx256m", "-cp",
                f"{work / 'harness'}{os.pathsep}{work / 'candidate'}", "ContractHarness"]
        with open(work / "stdin", "rb") as stdin:
            code, out, err = run(argv, work, args.timeout, stdin)
        if code is None:
            return fail(f"candidate timed out after {args.timeout:g}s and was killed", err)
        wanted = ("\n".join(transcript) + "\n").encode("ascii")
        if out != wanted:
            got = out.decode("ascii", "replace").splitlines()
            right = len(set(got) & set(transcript[1:-1]))
            return fail(f"{len(order) - right} of {len(order)} verdicts missing or wrong, or transcript "
                        "not framed by this run's nonce", err)
        if code != 0:
            return fail(f"harness exited with {code}", err)
    print(f"PASS {len(order)} short-code verdicts verified by the parent")
    return 0


if __name__ == "__main__":
    sys.exit(main())
