import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

CHECK = Path(__file__).with_name("check-candidate")
RUN = Path(__file__).with_name("run-contract")
SOURCE = "src/main/java/demo/ShortCode.java"
CORRECT = ["package demo;", "public final class ShortCode {",
           '    public static boolean isValid(String code) { return code != null && code.matches("[A-Za-z0-9]{8}"); }',
           "}"]


REAL_GIT = shutil.which("git")
_real = tuple(int(n) for n in re.search(r"(\d+)\.(\d+)\.(\d+)", subprocess.run(
    [REAL_GIT, "--version"], capture_output=True, text=True).stdout).groups())
SHIM_DIRS = []


def fake_git_env(version):
    """Environment whose PATH starts with a `git` that reports `version` and otherwise runs the real git."""
    shim = tempfile.mkdtemp()
    SHIM_DIRS.append(shim)
    script = Path(shim, "git")
    script.write_text(f'#!/bin/sh\n[ "$1" = "--version" ] && {{ echo "git version {version}"; exit 0; }}\n'
                      f'exec {REAL_GIT} "$@"\n')
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return dict(os.environ, PATH=shim + os.pathsep + os.environ["PATH"])


# Accept-path tests need git >= 2.45.1. If this machine's git is older, report a newer version through the shim
# (the real git still does the work); say so loudly, because it weakens what those tests prove.
if _real >= (2, 45, 1):
    ENV = None
else:
    ENV = fake_git_env("2.45.1")
    print(f"NOTE: local git is {'.'.join(map(str, _real))}; accept-path tests use a shim reporting 2.45.1", file=sys.stderr)


def addition(path, mode="100644", lines=("sample",), count=None):
    count = len(lines) if count is None else count
    header = "@@ -0,0 +1 @@" if count == 1 else f"@@ -0,0 +1,{count} @@"
    return (f"diff --git a/{path} b/{path}\nnew file mode {mode}\n"
            f"--- /dev/null\n+++ b/{path}\n{header}\n" + "".join(f"+{line}\n" for line in lines))


class CandidateScopeTest(unittest.TestCase):
    def check(self, patch, fixture="greenfield-short-code-v1", out=None, env=None):
        with tempfile.TemporaryDirectory() as directory:
            proposal = Path(directory) / "proposal.json"
            proposal.write_text(json.dumps({"fixture": fixture, "candidateDiff": patch}))
            args = [str(CHECK), str(proposal)] + ([str(out)] if out else [])
            return subprocess.run(args, capture_output=True, text=True, env=env or ENV)

    def accepted(self, patch):
        return self.check(patch).returncode == 0

    def test_allowed_source(self):
        self.assertTrue(self.accepted(addition(SOURCE)))

    def test_git_index_line_allowed(self):
        patch = addition(SOURCE).replace("new file mode 100644\n", "new file mode 100644\nindex 0000000..e69de29\n")
        self.assertTrue(self.accepted(patch))

    def test_extra_file(self):
        self.assertFalse(self.accepted(addition(SOURCE) + addition("extra.txt")))

    def test_second_copy_of_allowed_file(self):
        self.assertFalse(self.accepted(addition(SOURCE) + addition(SOURCE)))

    def test_symlink(self):
        self.assertFalse(self.accepted(addition(SOURCE, "120000")))

    def test_wrong_fixture(self):
        self.assertNotEqual(self.check(addition(SOURCE), fixture="other").returncode, 0)

    def test_malformed_patch(self):
        self.assertFalse(self.accepted("incomplete"))

    def test_binary_patch(self):
        prefix = f"diff --git a/{SOURCE} b/{SOURCE}\nnew file mode 100644\nindex 0000000..e69de29\n"
        self.assertFalse(self.accepted(prefix + "GIT binary patch\nliteral 3\nKcmZQzWB>~E0RRCA\n\nliteral 0\nKcmV+b0RR6000031\n\n"))
        self.assertFalse(self.accepted(prefix + f"Binary files /dev/null and b/{SOURCE} differ\n"))

    def test_oversize_diff(self):
        self.assertFalse(self.accepted(addition(SOURCE, lines=["// " + "x" * 70] * 1000)))

    def test_oversize_content_within_diff_limit(self):
        self.assertFalse(self.accepted(addition(SOURCE, lines=["x" * 99] * 400)))

    def test_trailing_prose(self):
        self.assertFalse(self.accepted(addition(SOURCE) + "This change adds the validator.\n"))
        self.assertFalse(self.accepted(addition(SOURCE) + "\n"))

    def test_understated_hunk_header(self):
        self.assertFalse(self.accepted(addition(SOURCE, lines=["sample", "hidden"], count=1)))

    def test_overstated_hunk_header(self):
        self.assertFalse(self.accepted(addition(SOURCE, lines=["sample"], count=3)))

    def test_crlf(self):
        self.assertFalse(self.accepted(addition(SOURCE).replace("\n", "\r\n")))
        self.assertFalse(self.accepted(addition(SOURCE, lines=["sample\r"])))

    def test_control_and_bidi_characters(self):
        self.assertFalse(self.accepted(addition(SOURCE, lines=["a\x00b"])))
        self.assertFalse(self.accepted(addition(SOURCE, lines=["/* ‮ */ int x;"])))

    def test_no_newline_marker(self):
        self.assertFalse(self.accepted(addition(SOURCE) + "\\ No newline at end of file\n"))

    def test_lone_surrogate(self):
        self.assertFalse(self.accepted(addition(SOURCE, lines=["\ud800"])))

    def test_context_line_in_new_file(self):
        self.assertFalse(self.accepted(addition(SOURCE, lines=["sample"]).replace("+sample", " sample")))

    def test_emitted_artifact_matches_staged_blob(self):
        lines = CORRECT
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "vetted"
            result = self.check(addition(SOURCE, lines=lines), out=out)
            self.assertEqual(result.returncode, 0, result.stderr)
            content = (out / "ShortCode.java").read_bytes()
            self.assertEqual(content, ("\n".join(lines) + "\n").encode())
            digest = hashlib.sha256(content).hexdigest()
            self.assertEqual((out / "ShortCode.java.sha256").read_text(), f"{digest}  ShortCode.java\n")
            blob = hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()
            self.assertEqual(result.stderr.split(), ["Candidate", "tree", "accepted:", blob, "sha256", digest])
            verdict = json.loads(result.stdout)
            self.assertEqual(result.stdout.count("\n"), 1)
            self.assertEqual(json.loads((out / "verdict.json").read_text()), verdict)
            patch = addition(SOURCE, lines=lines)
            proposal = json.dumps({"fixture": "greenfield-short-code-v1", "candidateDiff": patch}).encode()
            self.assertEqual({k: verdict[k] for k in verdict if k not in ("gitVersion", "checker")}, {
                "schema": 1, "accepted": True, "fixture": "greenfield-short-code-v1", "path": SOURCE, "mode": "100644",
                "proposalSha256": hashlib.sha256(proposal).hexdigest(), "diffSha256": hashlib.sha256(patch.encode()).hexdigest(),
                "blobId": blob, "contentSha256": digest})
            self.assertEqual(verdict["checker"], hashlib.sha256(CHECK.read_bytes()).hexdigest())
            self.assertRegex(verdict["gitVersion"], r"^git version \d+\.\d+")
            # Refuses to overwrite an existing artifact.
            self.assertNotEqual(self.check(addition(SOURCE), out=out).returncode, 0)
            self.assertEqual((out / "ShortCode.java").read_bytes(), content)

    def test_check_then_contract_chain(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "vetted"
            self.assertEqual(self.check(addition(SOURCE, lines=CORRECT), out=out).returncode, 0)
            digest = (out / "ShortCode.java.sha256").read_text().split()[0]
            source, verdict = str(out / "ShortCode.java"), str(out / "verdict.json")
            result = subprocess.run([str(RUN), "--sha256", digest, "--verdict", verdict, source],
                                    capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(result.stdout.startswith("PASS 1040 "), result.stdout)
            final = json.loads(result.stdout.splitlines()[-1])
            self.assertEqual((final["contract"], final["passed"], final["cases"], final["contentSha256"]),
                             ("short-code-v1", True, 1040, digest))
            self.assertRegex(final["harnessSha256"], "^[0-9a-f]{64}$")
            # A verdict for different bytes must not authorize this file.
            tampered = Path(directory) / "Other.java"
            tampered.write_bytes((out / "ShortCode.java").read_bytes() + b"// x\n")
            result = subprocess.run([str(RUN), "--verdict", verdict, str(tampered)], capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertFalse(json.loads(result.stdout.splitlines()[-1])["passed"])

    def test_rejection_prints_json_reason(self):
        result = self.check("incomplete")
        self.assertEqual(result.returncode, 1)
        verdict = json.loads(result.stdout)
        self.assertEqual(set(verdict), {"accepted", "reason"})
        self.assertFalse(verdict["accepted"])
        self.assertEqual(result.stderr.strip(), verdict["reason"])

    def test_rejection_writes_no_verdict(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "vetted"
            self.assertNotEqual(self.check(addition(SOURCE, mode="120000"), out=out).returncode, 0)
            self.assertFalse(out.exists())

    def test_old_git_is_refused(self):
        for version in ("2.39.0", "2.45.0", "2.9.5", "1.8.3.1"):
            result = self.check(addition(SOURCE), env=fake_git_env(version))
            self.assertEqual(result.returncode, 1, version)
            self.assertIn("older than the required 2.45.1", json.loads(result.stdout)["reason"])

    def test_minimum_and_decorated_git_versions_accepted(self):
        for version in ("2.45.1", "2.46.0-rc1", "2.50.1 (Apple Git-155)", "2.45.1.windows.1", "2.100.0"):
            result = self.check(addition(SOURCE), env=fake_git_env(version))
            self.assertEqual(result.returncode, 0, version + result.stderr)

    def test_unparsable_git_version_is_refused(self):
        result = self.check(addition(SOURCE), env=fake_git_env("banana"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot parse", json.loads(result.stdout)["reason"])


def tearDownModule():
    for shim in SHIM_DIRS:
        shutil.rmtree(shim, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
