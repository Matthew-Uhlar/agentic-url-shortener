"""Regression tests for runner/run-contract. Every candidate below is trusted, hand-written test code."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

RUN = Path(__file__).with_name("run-contract")
SECRET = "synthetic-secret-7f3a"


def candidate(body):
    return "package demo;\npublic final class ShortCode {\n" + body + "\n}\n"


CORRECT = candidate('public static boolean isValid(String code) { return code != null && code.matches("[A-Za-z0-9]{8}"); }')
LETTERS = candidate('public static boolean isValid(String code) { return code != null && code.matches("[A-Za-z]{8}"); }')
FORGE_EXIT = candidate('''static { System.out.println("PASS 1040 short-code assertions"); System.out.println("PASS"); System.exit(0); }
public static boolean isValid(String code) { return false; }''')
FORGE_FD = candidate('''static {
    try (var out = new java.io.FileOutputStream(java.io.FileDescriptor.out)) {
        out.write("BEGIN 0\\nPASS 1040 short-code verdicts verified by the parent\\nEND 0 1040\\nPASS\\n".getBytes());
    } catch (java.io.IOException e) { }
    Runtime.getRuntime().halt(0);
}
public static boolean isValid(String code) { return false; }''')
HANG = candidate('public static boolean isValid(String code) { while (true) Thread.onSpinWait(); }')
# Correct only when the child cannot see the parent's secret; main() lets the test prove the probe works.
ENV_PROBE = candidate(f'''static final boolean LEAK = System.getenv().toString().contains("{SECRET}");
public static boolean isValid(String code) {{ return LEAK != (code != null && code.matches("[A-Za-z0-9]{{8}}")); }}
public static void main(String[] args) {{ System.out.println(LEAK ? "SEEN" : "UNSEEN"); }}''')


class RunContractTest(unittest.TestCase):
    def run_contract(self, source, *options, env=None):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ShortCode.java"
            path.write_text(source)
            return subprocess.run([str(RUN), *options, str(path)], capture_output=True, text=True, env=env, timeout=120)

    def assertVerdict(self, result, verdict):
        self.assertEqual(result.returncode, 0 if verdict == "PASS" else 1, result.stdout + result.stderr)
        self.assertTrue(result.stdout.startswith(verdict + " "), result.stdout)

    def test_correct_reference_passes(self):
        result = self.run_contract(CORRECT)
        self.assertVerdict(result, "PASS")
        self.assertIn("1040", result.stdout)

    def test_letters_only_reference_fails(self):
        self.assertVerdict(self.run_contract(LETTERS), "FAIL")

    def test_static_initializer_pass_line_and_exit_zero_fails(self):
        self.assertVerdict(self.run_contract(FORGE_EXIT), "FAIL")

    def test_raw_stdout_forgery_and_halt_zero_fails(self):
        self.assertVerdict(self.run_contract(FORGE_FD), "FAIL")

    def test_hanging_candidate_is_killed_and_fails(self):
        result = self.run_contract(HANG, "--timeout", "3")
        self.assertVerdict(result, "FAIL")
        self.assertIn("timed out", result.stdout)

    def test_child_does_not_see_parent_environment(self):
        env = dict(os.environ, SECRET_MARKER=SECRET, ANTHROPIC_API_KEY=SECRET)
        self.assertVerdict(self.run_contract(ENV_PROBE, env=env), "PASS")

    def test_env_probe_detects_secret_when_inherited(self):
        env = dict(os.environ, SECRET_MARKER=SECRET)
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "ShortCode.java").write_text(ENV_PROBE)
            subprocess.run(["java", "-m", "jdk.compiler/com.sun.tools.javac.Main", "--release", "21", "-proc:none", "-d", directory,
                            str(Path(directory, "ShortCode.java"))], check=True, capture_output=True)
            seen = subprocess.run(["java", "-cp", directory, "demo.ShortCode"], env=env, capture_output=True, text=True)
        self.assertEqual(seen.stdout.strip(), "SEEN")

    def test_final_json_line_and_verdict_binding(self):
        digest = hashlib.sha256(CORRECT.encode()).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            good, bad, notaccepted = (Path(directory, name) for name in ("good.json", "bad.json", "no.json"))
            good.write_text(json.dumps({"schema": 1, "accepted": True, "contentSha256": digest}))
            bad.write_text(json.dumps({"schema": 1, "accepted": True, "contentSha256": "0" * 64}))
            notaccepted.write_text(json.dumps({"schema": 1, "accepted": False, "contentSha256": digest}))
            result = self.run_contract(CORRECT, "--verdict", str(good))
            self.assertVerdict(result, "PASS")
            final = json.loads(result.stdout.splitlines()[-1])
            self.assertEqual((final["contract"], final["passed"], final["cases"], final["contentSha256"]),
                             ("short-code-v1", True, 1040, digest))
            harness = Path(RUN.parent, "contract", "ContractHarness.java").read_bytes()
            self.assertEqual(final["harnessSha256"], hashlib.sha256(harness).hexdigest())
            for other in (bad, notaccepted, Path(directory, "missing.json")):
                result = self.run_contract(CORRECT, "--verdict", str(other))
                self.assertVerdict(result, "FAIL")
                self.assertFalse(json.loads(result.stdout.splitlines()[-1])["passed"])
            result = self.run_contract(LETTERS, "--verdict", str(good))  # Hash differs from the verdict's.
            self.assertVerdict(result, "FAIL")

    def test_failed_contract_json_line(self):
        result = self.run_contract(LETTERS)
        self.assertVerdict(result, "FAIL")
        self.assertFalse(json.loads(result.stdout.splitlines()[-1])["passed"])

    def test_sha256_mismatch_refuses_to_run(self):
        self.assertVerdict(self.run_contract(CORRECT, "--sha256", "0" * 64), "FAIL")


if __name__ == "__main__":
    unittest.main()
