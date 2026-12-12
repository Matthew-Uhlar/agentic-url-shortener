"""No provider, credentials, network, compilation or replay required."""
import unittest

import features
import offline_features


PAUSE = "Let creators pause and resume their own links."
LIMIT = "Limit each short link to 5 clicks."
CUSTOM = "Let signed-in users choose a custom 8-character code."


class OfflineFeatures(unittest.TestCase):
    def draft(self, text):
        result = offline_features.preview(text)
        self.assertEqual(result["status"], "rules")
        self.assertTrue(result["summary"] and result["criteria"])
        program = features.validate(result["program"])
        checks = features.run_tests(program, 27, 123)
        self.assertTrue(all(row["passed"] for row in checks), checks)
        return program

    def apply(self, program, signed_in=True, value=""):
        result = features.evaluate(program, "https://example.com/docs", value, signed_in, 27, 123)
        self.assertEqual((result["minutes"], result["capacity"]), (27, 123))
        return result

    def test_creator_management(self):
        for text in (PAUSE, "Pause and resume my own links.",
                     "Allow link creators to suspend and restore their short links.",
                     "Let creators pause and resume short links they created."):
            with self.subTest(text=text):
                program = self.draft(text)
                self.assertEqual(program["field"], "")
                self.assertEqual(program["rules"], {"allowPause": "signedIn"})
                for signed in (True, False):
                    result = self.apply(program, signed)
                    self.assertIs(result["allowPause"], signed)
                    self.assertTrue(result["allow"])

    def test_click_limit_and_bounds(self):
        for text, count in ((LIMIT, 5), ("LIMIT   EACH LINK TO 1 CLICK", 1),
                            ("Set a maximum of 100000 clicks per short link.", 100000)):
            with self.subTest(text=text):
                program = self.draft(text)
                for signed in (True, False):
                    result = self.apply(program, signed)
                    self.assertEqual(result["maxClicks"], count)
                    self.assertFalse(result["allowPause"])

    def test_custom_code_requires_identity_and_valid_input(self):
        for text in (CUSTOM, "Enable custom short codes for signed-in users.",
                     "Allow signed in users to choose their own short codes."):
            program = self.draft(text)
            self.assertTrue(program["field"])
            for signed in (True, False):
                blank = self.apply(program, signed)
                self.assertTrue(blank["allow"])
                self.assertEqual(blank["code"], "")
            self.assertEqual(self.apply(program, True, "Demo1234")["code"], "Demo1234")
            for signed, code in ((False, "Demo1234"), (True, "short"), (True, "abcd-123"),
                                 (True, "abc1234é"), (True, "123456789"), (True, " abc1234")):
                blocked = self.apply(program, signed, code)
                self.assertFalse(blocked["allow"])
                self.assertTrue(blocked["message"])
                self.assertEqual(blocked["code"], "")

    def test_no_partial_matches_or_scope_guessing(self):
        for text in (None, [], 1, "", "Let users suspend links.", "Enable custom codes.",
                     "Let creators pause and resume other people's links.",
                     "Allow signed-in users to set custom 9-character codes.",
                     "Give guests access to custom codes.", "Limit each link to -1 clicks.",
                     "Limit every link to 0 clicks.", "Limit each link to 100001 clicks.",
                     "Limit each link to 1.5 clicks.", "Limit each link to 2 clicks per day.",
                     "Do not " + PAUSE, PAUSE + " " + LIMIT, CUSTOM + " Also email the creator.",
                     "Set link lifetime to 15 minutes.", LIMIT + " " * 4000):
            with self.subTest(text=str(text)[:80]):
                self.assertIsNone(offline_features.preview(text))

    def test_programs_are_fresh_and_deterministic(self):
        first = self.draft(PAUSE)
        second = self.draft(PAUSE)
        self.assertEqual(first, second)
        first["rules"].clear()
        self.assertEqual(self.draft(PAUSE), second)


if __name__ == "__main__":
    unittest.main()
