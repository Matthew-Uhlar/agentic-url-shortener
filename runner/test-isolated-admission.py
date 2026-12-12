import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from admit_candidate import MAX_DIFF_BYTES, MAX_PROPOSAL_BYTES, ProposalError, read_proposal

CHECK = Path(__file__).with_name("admit_candidate.py")
SOURCE = "src/main/java/demo/ShortCode.java"


def addition(path, mode="100644"):
    return (f"diff --git a/{path} b/{path}\nnew file mode {mode}\n"
            f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+sample\n")


class CandidateScopeTest(unittest.TestCase):
    def check(self, patch, fixture="greenfield-short-code-v1"):
        with tempfile.TemporaryDirectory() as directory:
            proposal = Path(directory) / "proposal.json"
            proposal.write_text(json.dumps({"fixture": fixture, "candidateDiff": patch}))
            return subprocess.run([sys.executable, "-I", str(CHECK), str(proposal)], capture_output=True).returncode

    def test_allowed_source(self):
        self.assertEqual(self.check(addition(SOURCE)), 0)

    def test_extra_file(self):
        self.assertNotEqual(self.check(addition(SOURCE) + addition("extra.txt")), 0)

    def test_symlink(self):
        self.assertNotEqual(self.check(addition(SOURCE, "120000")), 0)

    def test_wrong_fixture(self):
        self.assertNotEqual(self.check(addition(SOURCE), fixture="other"), 0)

    def test_malformed_patch(self):
        self.assertNotEqual(self.check("incomplete"), 0)


class CanonicalPatchTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.proposal = Path(directory.name) / "proposal.json"
        self.record = {"fixture": "greenfield-short-code-v1", "candidateDiff": addition(SOURCE)}

    def write(self, patch):
        self.record["candidateDiff"] = patch
        self.proposal.write_bytes(json.dumps(self.record).encode("utf-8"))

    def test_returns_exact_bytes_and_git_blob_name(self):
        patch = addition(SOURCE).replace("--- /dev/null", "index 0000000..1234567\n--- /dev/null")
        patch = patch.replace("+1 @@", "+1,2 @@").replace("+sample", "+// 雪\u2028😀\n+class Sample {}")
        for ending, final_lf in [("", b"\n"), ("\\ No newline at end of file\n", b"")]:
            with self.subTest(ending=ending):
                self.write(patch + ending)
                source = "// 雪\u2028😀\nclass Sample {}".encode("utf-8") + final_lf
                self.assertEqual(read_proposal(self.proposal), (source, (patch + ending).encode("utf-8")))
                blob = hashlib.sha1(f"blob {len(source)}\0".encode() + source).hexdigest()
                result = subprocess.run([sys.executable, "-I", str(CHECK), str(self.proposal)], capture_output=True, check=True)
                self.assertEqual(result.stdout.decode(), f"Candidate tree accepted: {blob}\n")

    def test_hunk_grammar_and_scope(self):
        patch = addition(SOURCE)
        mutations = [
            patch.replace("a/" + SOURCE, "a/somewhere-else", 1),
            patch.replace("+++ b/" + SOURCE, "+++ b/src/main/java/demo/../demo/ShortCode.java"),
            patch.replace("new file mode 100644\n", ""),
            patch.replace("100644", "100755"),
            patch.replace("--- /dev/null", "index 1234567..abcdef0\n--- /dev/null"),
            patch.replace("--- /dev/null", "GIT binary patch\n--- /dev/null"),
            patch.replace("@@ -0,0", "@@ -1,1"),
            patch.replace("+1 @@", "+2 @@"),
            patch.replace("+1 @@", "+1,2 @@"),
            patch.replace("+1 @@", "+1,00 @@"),
            patch.replace("+1 @@", "+1,999999999999999999 @@"),
            patch.replace("+sample", " sample"),
            patch.replace("+sample", "-sample"),
            patch + "trailer\n", patch + "+overflow\n", patch + "\n",
            patch + "@@ -0,0 +1 @@\n+again\n",
            patch + patch, patch[:-1], patch + "\\ No newline at end of file",
            patch.replace("+sample", "+sample\x00"), patch.replace("+sample", "+sample\x1b"),
            patch.replace("+sample", "+sample "), patch.replace("+sample", "+ \tsample"),
            patch.replace("+sample", "+"), patch.replace("+sample", "+\ud800"),
        ]
        for bad in mutations:
            with self.subTest(patch=repr(bad)[-80:]):
                self.write(bad)
                with self.assertRaises(ProposalError):
                    read_proposal(self.proposal)

    def test_envelope_and_byte_limits(self):
        encoded = json.dumps(self.record).encode()
        for raw in [b"[]", b"null", b"\xff", encoded + b"{}", encoded.replace(
                b'"fixture":', b'"fixture": "other", "fixture":'), b"[" * 2000 + b"]" * 2000,
                encoded + b" " * MAX_PROPOSAL_BYTES]:
            with self.subTest(length=len(raw)):
                self.proposal.write_bytes(raw)
                with self.assertRaises(ProposalError):
                    read_proposal(self.proposal)
        self.write(addition(SOURCE).replace("sample", "X" * MAX_DIFF_BYTES))
        with self.assertRaises(ProposalError):
            read_proposal(self.proposal)

    def test_source_size_counts_utf8_bytes_including_final_newline(self):
        line = "é" * 32767 + "x"
        self.write(addition(SOURCE).replace("sample", line))
        source, _ = read_proposal(self.proposal)
        self.assertEqual(len(source), 65536)
        self.write(addition(SOURCE).replace("sample", line + "x"))
        with self.assertRaises(ProposalError):
            read_proposal(self.proposal)

    def test_rejects_symlink_to_an_otherwise_valid_proposal(self):
        self.write(addition(SOURCE))
        linked = self.proposal.with_name("linked.json")
        linked.symlink_to(self.proposal)
        with self.assertRaises(ProposalError):
            read_proposal(linked)

    def test_rejects_directory(self):
        with self.assertRaises(ProposalError):
            read_proposal(self.proposal.parent)

    def test_rejects_nonregular_input(self):
        os.mkfifo(self.proposal)
        with self.assertRaises(ProposalError):
            read_proposal(self.proposal)


if __name__ == "__main__":
    unittest.main()
