"""Admission: strict diff parsing plus the before/after tree manifest."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import admission  # noqa: E402
from admission import AdmissionError  # noqa: E402

REQ = "ab" * 32
REV = "cd" * 32
POM = "<project>\n  <artifactId>shortener</artifactId>\n</project>\n"


def add_file(path, text):
    lines = text.splitlines()
    body = "".join("+" + line + "\n" for line in lines)
    return (f"diff --git a/{path} b/{path}\nnew file mode 100644\n"
            f"index 0000000..1111111\n--- /dev/null\n+++ b/{path}\n"
            f"@@ -0,0 +1,{len(lines)} @@\n{body}")


GOOD = (add_file("shortener/src/main/java/dev/shortener/app/App.java",
                 "package dev.shortener.app;\nclass App {}")
        + "diff --git a/shortener/pom.xml b/shortener/pom.xml\n"
          "index 1111111..2222222 100644\n--- a/shortener/pom.xml\n+++ b/shortener/pom.xml\n"
          "@@ -1,3 +1,4 @@\n <project>\n   <artifactId>shortener</artifactId>\n"
          "+  <version>0.1.0-SNAPSHOT</version>\n </project>\n"
        + add_file("docs/shortener/NOTES.md", "# Notes"))


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.baseline = self.dir / "baseline"
        (self.baseline / "shortener").mkdir(parents=True)
        (self.baseline / "shortener/pom.xml").write_text(POM)
        (self.baseline / "README.md").write_text("root\n")
        self.n = 0

    def tearDown(self):
        self.tmp.cleanup()

    def admit(self, diff):
        self.n += 1
        return admission.admit(diff.encode(), self.baseline, self.dir / f"tree{self.n}")

    def rejects(self, diff, fragment):
        with self.assertRaises(AdmissionError) as ctx:
            self.admit(diff)
        self.assertIn(fragment, str(ctx.exception))

    def proposal(self, **record):
        path = self.dir / "proposal.json"
        path.write_text(json.dumps(record))
        return path

    # -- accepted
    def test_good_multi_file_diff(self):
        admitted = self.admit(GOOD)
        self.assertEqual(sorted(admitted), ["docs/shortener/NOTES.md", "shortener/pom.xml",
                                            "shortener/src/main/java/dev/shortener/app/App.java"])
        tree = self.dir / "tree1"
        self.assertIn("0.1.0-SNAPSHOT", (tree / "shortener/pom.xml").read_text())
        self.assertEqual(admitted["docs/shortener/NOTES.md"],
                         admission.sha256(b"# Notes\n"))
        self.assertEqual((self.baseline / "shortener/pom.xml").read_text(), POM)
        self.assertEqual(len(admission.candidate_digest(admitted)), 64)

    def test_empty_baseline_greenfield(self):
        diff = add_file("shortener/pom.xml", "<project/>")
        admitted = admission.admit(diff.encode(), None, self.dir / "green")
        self.assertEqual(list(admitted), ["shortener/pom.xml"])

    # -- path rules
    def test_path_outside_allowed_prefixes(self):
        self.rejects(add_file("runner/evil.py", "x"), "outside shortener/")
        self.rejects(add_file("docs/other.md", "x"), "outside shortener/")
        self.rejects(add_file("shortenerx/a.txt", "x"), "outside shortener/")

    def test_dot_dot_escape(self):
        self.rejects(add_file("shortener/../runner/x.py", "x"), "path escape")
        self.rejects(add_file("shortener/./x.py", "x"), "path escape")

    def test_absolute_and_odd_paths(self):
        self.rejects(add_file("/etc/passwd", "x"), "unsupported characters")
        self.rejects(add_file("shortener/a b.txt", "x"), "unsupported characters")
        self.rejects(add_file("shortener/.git/config", "x"), "path escape")

    def test_rename_header_mismatch(self):
        diff = add_file("shortener/a.txt", "x").replace("b/shortener/a.txt\nnew",
                                                        "b/shortener/b.txt\nnew", 1)
        self.rejects(diff, "renames")

    # -- operation rules
    def test_symlink(self):
        diff = ("diff --git a/shortener/link b/shortener/link\nnew file mode 120000\n"
                "index 0000000..1111111\n--- /dev/null\n+++ b/shortener/link\n"
                "@@ -0,0 +1 @@\n+/etc/passwd\n\\ No newline at end of file\n")
        self.rejects(diff, "regular non-executable")

    def test_executable(self):
        self.rejects(add_file("shortener/run.sh", "echo").replace("100644", "100755"),
                     "regular non-executable")

    def test_mode_change(self):
        diff = ("diff --git a/shortener/pom.xml b/shortener/pom.xml\n"
                "old mode 100644\nnew mode 100755\n")
        self.rejects(diff, "mode changes")

    def test_deletion(self):
        diff = ("diff --git a/shortener/pom.xml b/shortener/pom.xml\ndeleted file mode 100644\n"
                "index 1111111..0000000\n--- a/shortener/pom.xml\n+++ /dev/null\n"
                "@@ -1,3 +0,0 @@\n-<project>\n-  <artifactId>shortener</artifactId>\n-</project>\n")
        self.rejects(diff, "deletions")

    def test_binary_patch(self):
        diff = ("diff --git a/shortener/x.bin b/shortener/x.bin\nnew file mode 100644\n"
                "index 0000000..1111111\nGIT binary patch\nliteral 3\nKcmZQzWB>pF\n\n"
                "literal 0\nHcmV?d00001\n\n")
        self.rejects(diff, "binary")
        self.rejects(add_file("shortener/x.txt", "a\x00b"), "binary")

    def test_oversized_file(self):
        self.rejects(add_file("shortener/big.txt", "\n".join(["x" * 1000] * 300)), "256 KiB")

    def test_oversized_diff(self):
        with self.assertRaises(AdmissionError):
            admission.admit(b"x" * (admission.MAX_DIFF_BYTES + 1), self.baseline, self.dir / "t")

    def test_hunk_count_mismatch_and_smuggled_section(self):
        diff = add_file("shortener/a.txt", "one\ntwo").replace("+1,2 @@", "+1,1 @@")
        self.rejects(diff, "malformed diff --git header")
        smuggled = add_file("shortener/a.txt", "x") + "--- /dev/null\n+++ b/runner/x.py\n@@ -0,0 +1 @@\n+x\n"
        self.rejects(smuggled, "malformed diff --git header")

    def test_add_existing_or_modify_missing(self):
        self.rejects(add_file("shortener/pom.xml", "x"), "already exists")
        diff = ("diff --git a/shortener/nope.txt b/shortener/nope.txt\nindex 1111111..2222222 100644\n"
                "--- a/shortener/nope.txt\n+++ b/shortener/nope.txt\n@@ -1 +1 @@\n-a\n+b\n")
        self.rejects(diff, "not in the baseline")

    def test_context_mismatch_fails_git_check(self):
        diff = ("diff --git a/shortener/pom.xml b/shortener/pom.xml\nindex 1111111..2222222 100644\n"
                "--- a/shortener/pom.xml\n+++ b/shortener/pom.xml\n@@ -1 +1 @@\n-<wrong>\n+<x>\n")
        self.rejects(diff, "git apply --check")

    def test_symlinked_baseline_dir_is_not_followed(self):
        os.symlink("/tmp", self.baseline / "shortener/out")
        self.rejects(add_file("shortener/out/x.txt", "x"), "git apply --check")

    # -- proposal envelope
    def test_proposal_fixture_and_requirement(self):
        ok = self.proposal(fixture="greenfield-shortener-core", candidateDiff=GOOD)
        self.assertEqual(admission.read_proposal(ok, "greenfield-shortener-core", REQ), GOOD.encode())
        with self.assertRaisesRegex(AdmissionError, "fixture"):
            admission.read_proposal(ok, "brownfield-click-analytics", REQ)
        same = self.proposal(fixture="greenfield-shortener-core", requirementSha256=REQ,
                             candidateDiff=GOOD)
        admission.read_proposal(same, "greenfield-shortener-core", REQ)
        wrong = self.proposal(fixture="greenfield-shortener-core", requirementSha256="cd" * 32,
                              candidateDiff=GOOD)
        with self.assertRaisesRegex(AdmissionError, "requirement digest"):
            admission.read_proposal(wrong, "greenfield-shortener-core", REQ)

    def test_proposal_shape(self):
        path = self.dir / "dup.json"
        path.write_text('{"fixture": "a", "fixture": "a", "candidateDiff": "x"}')
        with self.assertRaisesRegex(AdmissionError, "duplicate"):
            admission.read_proposal(path, "a", REQ)
        path.write_text("not json")
        with self.assertRaisesRegex(AdmissionError, "JSON"):
            admission.read_proposal(path, "a", REQ)
        with self.assertRaisesRegex(AdmissionError, "candidateDiff"):
            admission.read_proposal(self.proposal(fixture="a"), "a", REQ)
        os.symlink(path, self.dir / "link.json")
        with self.assertRaisesRegex(AdmissionError, "could not read"):
            admission.read_proposal(self.dir / "link.json", "a", REQ)



    # -- targetPaths from trusted scenario data
    def test_target_paths_enforced_exactly(self):
        brown = admission.compile_targets(["shortener/src/**", "docs/shortener/README.md"])
        green = admission.compile_targets(["shortener/pom.xml", "shortener/src/**",
                                           "docs/shortener/README.md"])
        pom = ("diff --git a/shortener/pom.xml b/shortener/pom.xml\n"
               "index 1111111..2222222 100644\n--- a/shortener/pom.xml\n+++ b/shortener/pom.xml\n"
               "@@ -1,3 +1,4 @@\n <project>\n   <artifactId>shortener</artifactId>\n"
               "+  <version>0.1.0-SNAPSHOT</version>\n </project>\n")
        with self.assertRaisesRegex(AdmissionError, "targetPaths"):
            admission.admit(pom.encode(), self.baseline, self.dir / "b1", targets=brown)
        self.assertEqual(list(admission.admit(pom.encode(), self.baseline, self.dir / "g1",
                                              targets=green)), ["shortener/pom.xml"])
        for path in ("docs/shortener/NOTES.md", "shortener/README.md", "shortener/.mvn/x.config"):
            with self.assertRaisesRegex(AdmissionError, "targetPaths"):
                admission.parse_diff(add_file(path, "x").encode(), brown)
        admission.parse_diff(add_file("shortener/src/a/b/C.java", "x").encode(), brown)
        admission.parse_diff(add_file("docs/shortener/README.md", "x").encode(), brown)
        # hard denies still apply even if a glob would allow them
        wide = admission.compile_targets(["**"])
        with self.assertRaisesRegex(AdmissionError, "outside shortener/"):
            admission.parse_diff(add_file("runner/x.py", "x").encode(), wide)

    def test_glob_semantics(self):
        rx = admission.glob_regex("shortener/src/*.java")
        self.assertTrue(rx.fullmatch("shortener/src/A.java"))
        self.assertFalse(rx.fullmatch("shortener/src/a/A.java"))
        self.assertTrue(admission.glob_regex("shortener/src/**").fullmatch("shortener/src/a/b"))

    # -- canonical baseline identity
    def test_manifest_digest_ignores_permission_bits_but_not_exec(self):
        def digest_with(mode):
            tree = self.dir / f"m{mode:o}"
            (tree / "shortener").mkdir(parents=True)
            f = tree / "shortener/pom.xml"
            f.write_text(POM)
            f.chmod(mode)
            return admission.manifest_digest(admission.manifest(tree))
        base = digest_with(0o644)
        self.assertEqual(base, digest_with(0o664))
        self.assertEqual(base, digest_with(0o600))
        self.assertNotEqual(base, digest_with(0o755))

    def test_proposal_answer_must_match(self):
        p = self.proposal(fixture="a", candidateDiff=GOOD, answer="policy-only",
                          requirementSha256=REQ, revisedRequirementSha256=REV)
        admission.read_proposal(p, "a", REQ, "policy-only", REV)
        with self.assertRaisesRegex(AdmissionError, "answer"):
            admission.read_proposal(p, "a", REQ, "policy-and-expiry", REV)

    def test_clarified_proposal_is_bound_to_its_effective_revision(self):
        full = dict(fixture="a", candidateDiff=GOOD, answer="policy-only",
                    requirementSha256=REQ, revisedRequirementSha256=REV)
        admission.read_proposal(self.proposal(**full), "a", REQ, "policy-only", REV)
        for drop, why in (("answer", "answer"), ("requirementSha256", "requirement digest"),
                          ("revisedRequirementSha256", "revised requirement digest")):
            record = {k: v for k, v in full.items() if k != drop}
            with self.assertRaisesRegex(AdmissionError, why):
                admission.read_proposal(self.proposal(**record), "a", REQ, "policy-only", REV)
        stale = dict(full, revisedRequirementSha256="ee" * 32)  # an older revision
        with self.assertRaisesRegex(AdmissionError, "stale"):
            admission.read_proposal(self.proposal(**stale), "a", REQ, "policy-only", REV)

    def test_reserved_reviewer_path_is_never_admitted(self):
        wide = admission.compile_targets(["shortener/src/**"])
        for path in ("shortener/src/test/java/dev/shortener/reviewer/ReviewerCodeCollisionTest.java",
                     "shortener/src/test/java/dev/shortener/reviewer/x/Y.java"):
            with self.assertRaisesRegex(AdmissionError, "reserved"):
                admission.parse_diff(add_file(path, "class X {}").encode(), wide)


class BindingTests(unittest.TestCase):
    """Answer, criteria, paths, baseline and verifier come from the real scenario files."""
    ROOT = HERE.parents[2]

    def bind(self, scenario, verifier, answer=None, baseline=None):
        return admission.bind(self.ROOT, scenario, verifier, answer, baseline)

    def test_ambiguous_answers_bind_to_their_verifier(self):
        full = self.bind("ambiguous-safer-links", "verify", "policy-and-expiry")
        only = self.bind("ambiguous-safer-links", "verify-policy-only", "policy-only")
        self.assertEqual(full["requirementSha256"], only["requirementSha256"])
        self.assertNotEqual(full["revisedRequirementSha256"], only["revisedRequirementSha256"])
        answers = self.ROOT / "scenarios/ambiguous-safer-links/replay/answers"
        self.assertEqual(only["revisedRequirementSha256"], admission.sha256(
            (answers / "policy-only/requirements.json").read_bytes()))
        self.assertEqual((full["answer"], only["answer"]), ("policy-and-expiry", "policy-only"))
        self.assertEqual(full["stages"], [1, 2, 3])
        self.assertEqual(full["baselineStages"], [1, 2])

    def test_mismatched_unknown_or_missing_answer_is_refused(self):
        with self.assertRaisesRegex(AdmissionError, "requires .*verify-policy-only"):
            self.bind("ambiguous-safer-links", "verify", "policy-only")
        with self.assertRaisesRegex(AdmissionError, "requires .*contract/verify,"):
            self.bind("ambiguous-safer-links", "verify-policy-only", "policy-and-expiry")
        with self.assertRaisesRegex(AdmissionError, "unknown"):
            self.bind("ambiguous-safer-links", "verify", "both")
        with self.assertRaisesRegex(AdmissionError, "required"):
            self.bind("ambiguous-safer-links", "verify")
        with self.assertRaisesRegex(AdmissionError, "no clarification"):
            self.bind("greenfield-shortener-core", "verify", "policy-only")

    def test_answer_scope_comes_from_the_answer_plan(self):
        only = self.bind("ambiguous-safer-links", "verify-policy-only", "policy-only")
        full = self.bind("ambiguous-safer-links", "verify", "policy-and-expiry")
        migration = "shortener/src/main/resources/db/migration/V3__link_expiry.sql"
        self.assertNotIn(migration, only["answerTargetPaths"])
        self.assertIn(migration, full["answerTargetPaths"])
        with self.assertRaisesRegex(AdmissionError, "targetPaths"):
            admission.parse_diff(add_file(migration, "select 1;").encode(), only["targets"])
        admission.parse_diff(add_file(migration, "select 1;").encode(), full["targets"])
        policy = "shortener/src/main/java/dev/shortener/app/policy/Host.java"
        for binding in (only, full):
            admission.parse_diff(add_file(policy, "class Host {}").encode(), binding["targets"])
            # a path in the scenario globs but in no task of the plan is refused
            with self.assertRaisesRegex(AdmissionError, "targetPaths"):
                admission.parse_diff(add_file("shortener/src/main/java/dev/shortener/app/"
                                              "analytics/X.java", "x").encode(),
                                     binding["targets"])

    def test_scenario_paths_and_baseline(self):
        brown = self.bind("brownfield-click-analytics", "verify")
        self.assertNotIn("shortener/pom.xml", brown["targetPaths"])
        self.assertIsNone(self.bind("greenfield-shortener-core", "verify")["baselineStages"])
        with self.assertRaisesRegex(AdmissionError, "baseline"):
            self.bind("brownfield-click-analytics", "verify",
                      baseline=self.ROOT / "scenarios/ambiguous-safer-links/baseline")
        self.bind("brownfield-click-analytics", "verify",
                  baseline=self.ROOT / "scenarios/brownfield-click-analytics/baseline")

if __name__ == "__main__":
    unittest.main()
