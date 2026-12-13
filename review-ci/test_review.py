import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from audit import assess, reviewed


class ReviewPolicy(unittest.TestCase):
    def test_dependency_policy(self):
        cases = [("Critical", "unknown"), ("High", "fixed"), ("High", "not-fixed"), ("Medium", "fixed")]
        result = assess({"matches": [{"vulnerability": {"severity": severity, "fix": {"state": fix}}}
                                       for severity, fix in cases]})
        self.assertEqual(result["blocking"], 2)
        self.assertEqual(result["matchesBySeverity"]["High"], 2)

    def test_unrecognized_results_stop_review(self):
        with self.assertRaises(KeyError):
            assess({})
        with self.assertRaises(ValueError):
            assess({"matches": [{"vulnerability": {"severity": "unexpected"}}]})

    def test_changed_bytes_or_new_matches_are_never_exempt(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            path = root / "receipt.json"
            path.write_bytes(b"{}")
            known = {path.name: [hashlib.sha256(path.read_bytes()).hexdigest(), 1]}
            match = {"RuleID": "generic-api-key", "File": str(path), "StartLine": 1, "EndLine": 1}
            self.assertTrue(reviewed(root, match, known))
            self.assertFalse(reviewed(root, {**match, "RuleID": "other"}, known))
            self.assertFalse(reviewed(root, {**match, "EndLine": 2}, known))
            path.write_bytes(b"{}\n")
            self.assertFalse(reviewed(root, match, known))


if __name__ == "__main__":
    unittest.main()
