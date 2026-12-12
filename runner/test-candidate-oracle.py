"""Tests use handcrafted replies and Java source owned by this test."""

from pathlib import Path
import subprocess
import tempfile
import unittest

from candidate_oracle import build_batch, check_reply


class ProtocolTest(unittest.TestCase):
    def test_parent_checks_complete_current_results(self):
        _, expected = build_batch()
        records = [
            case.token + (b"\ttrue\n" if case.answer else b"\tfalse\n")
            for case in expected
        ]
        output = b"".join(records)
        self.assertTrue(check_reply(expected, output, b"", 0)[0])
        _, fresh = build_batch()
        self.assertFalse(check_reply(fresh, output, b"", 0)[0])
        wrong = expected[0].token + (b"\tfalse\n" if expected[0].answer else b"\ttrue\n")
        for label, reply in (
            ("missing", b"".join(records[:-1])),
            ("incorrect", wrong + b"".join(records[1:])),
            ("truncated", output[:-1]),
            ("duplicate", records[1] + b"".join(records[1:])),
            ("extra", output + records[0]),
        ):
            with self.subTest(label=label):
                self.assertFalse(check_reply(expected, reply, b"", 0)[0])
        self.assertFalse(check_reply(expected, output, b"", 1)[0])


class ProbeTest(unittest.TestCase):
    def test_class_declaration(self):
        probe = Path(__file__).resolve().with_name("Probe.java")
        request, expected = build_batch()
        for declaration, accepted in (
            ("public final class ShortCode {", True),
            ("public class ShortCode {", False),
            ("final class ShortCode {", False),
            ("public enum ShortCode { ;", False),
            ("public record ShortCode() {", False),
        ):
            with self.subTest(declaration=declaration), tempfile.TemporaryDirectory() as tmp:
                source = Path(tmp, "ShortCode.java")
                source.write_text(
                    "package demo; " + declaration
                    + ' public static boolean isValid(String s) {'
                    + ' return s != null && s.matches("[A-Za-z0-9]{8}"); } }'
                )
                subprocess.run(
                    ["java", "-m", "jdk.compiler/com.sun.tools.javac.Main", "-proc:none",
                     "-d", tmp, str(source), str(probe)],
                    check=True, capture_output=True, timeout=20,
                )
                child = subprocess.run(
                    ["java", "-cp", tmp, "demo.Probe"], input=request,
                    capture_output=True, timeout=10,
                )
                passed, reason = check_reply(expected, child.stdout, child.stderr, child.returncode)
                self.assertEqual(accepted, passed, reason)
                if not accepted:
                    self.assertIn(b"expected public final class demo.ShortCode", child.stderr)


if __name__ == "__main__":
    unittest.main()
