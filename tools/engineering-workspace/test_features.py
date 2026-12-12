"""Offline contract for the URL expression interpreter."""
from copy import deepcopy
import unittest

from feature_checks import _patch, correct
from features import evaluate, run_tests, same_rules, validate


URL = "https://EXAMPLE.org:443/Docs/ABC?q=9#here"
OTHER = "https://example.net/"


def sample(rule="allowPause", expression="signedIn", first=True, second=False):
    return dict(field="Tag", rules={rule: expression}, tests=[
        dict(url=URL, value=" AbCd1234 ", signedIn=True, expect={rule: first}),
        dict(url=OTHER, value="", signedIn=False, expect={rule: second}),
    ])


def apply(program, url=URL, value=" AbCd1234 ", signed=True):
    return evaluate(program, url, value, signed, 45, 700)


def scoped(expression="7 if path.startswith('trial/') else minutes"):
    return dict(field="", rules=dict(minutes=expression), tests=[
        dict(url="https://example.com/trial/abc", signedIn=False, value="", expect=dict(minutes=7)),
        dict(url="https://example.com/other/abc", signedIn=False, value="", expect=dict(minutes=60))])


class CorrectionTests(unittest.TestCase):
    def test_repair_preserves_source_and_original_failures_and_is_not_repeatable(self):
        source = scoped()
        original = deepcopy(source)
        self.assertFalse(run_tests(source, 60, 1024)[0]["passed"])
        result, reason = correct(source, "/trial/", dict(minutes=7))
        self.assertIn("leading slash", reason)
        self.assertEqual(result["rules"], dict(minutes="7 if path.startswith('/trial/') else minutes"))
        self.assertEqual(result["tests"], source["tests"])
        self.assertTrue(all(row["passed"] for row in run_tests(result, 60, 1024)))
        self.assertIsNone(correct(result, "/trial/", dict(minutes=7)))
        result["tests"][0]["expect"]["minutes"] = 8
        self.assertEqual(source, original)

    def test_other_prefix_preserves_case_and_scope(self):
        source = scoped('19 if startswith(path, "Offer_1/") else minutes')
        result, _ = correct(source, "/Offer_1/", dict(minutes=19))
        for suffix, expected in [("Offer_1/x", 19), ("offer_1/x", 60), ("other/Offer_1/x", 60)]:
            self.assertEqual(evaluate(result, OTHER + suffix, "", False, 60, 1024)["minutes"], expected)
        # A conflicting model test remains a failure. Never rewrite it to pass.
        self.assertFalse(run_tests(result, 60, 1024)[0]["passed"])

    def test_only_exact_explicit_creator_phrase_may_be_quoted(self):
        source = scoped("7 if startswith(path, '/trial/') else minutes")
        source["rules"]["message"] = "Trial link ready if startswith(path, '/trial/') else ''"
        for row, message in zip(source["tests"], ("Trial link ready", "")):
            row["expect"]["message"] = message
        changes = dict(minutes=7, message="Trial link ready")
        result, reason = correct(source, "/trial/", changes)
        self.assertIn("Quoted", reason)
        self.assertEqual(result["rules"]["minutes"], source["rules"]["minutes"])
        self.assertTrue(all(row["passed"] for row in run_tests(result, 60, 1024)))
        self.assertIsNone(correct(source, "/trial/", dict(minutes=7, message="Other message")))
        self.assertIsNone(correct(source, "/trial/", dict(minutes=7)))
        source["rules"]["message"] = "Trial link ready if startswith(path, 'other/') else ''"
        self.assertIsNone(correct(source, "/trial/", changes))

    def test_never_change_duration_scope_fallback_or_other_behavior(self):
        for expression in ("20 if path.startswith('trial/') else minutes",
                           "7 if path.startswith('Trial/') else minutes",
                           "7 if path.startswith('trial') else minutes",
                           "7 if query.startswith('trial/') else minutes",
                           "7 if startswith(url, 'trial/') else minutes",
                           "7 if path.startswith('trial/') and signedIn else minutes",
                           "7 if path.startswith('trial/') else 20",
                           "7 if path.startswith('trial/') else value",
                           "7 if path.startswith('trial/') else len(path)",
                           "7 if path.startswith('trial/') else open('file')",
                           "7 if path.startswith('trial/') else minutes" + " " * 512, None, []):
            with self.subTest(expression=expression):
                self.assertIsNone(correct(scoped(expression), "/trial/", dict(minutes=7)))
        for program in (None, {}, [], scoped() | dict(rules={}), scoped() | dict(field="Tag"),
                        scoped() | dict(extra=True), scoped() | dict(tests=[]),
                        scoped() | dict(rules=scoped()["rules"] | dict(allow="signedIn"))):
            self.assertIsNone(correct(program, "/trial/", dict(minutes=7)))
        for changes in (None, {}, dict(minutes=True), dict(minutes="7"), dict(minutes=8)):
            self.assertIsNone(correct(scoped(), "/trial/", changes))
        for prefix in (None, "", "trial/", "//trial/", "/other/"):
            self.assertIsNone(correct(scoped(), prefix, dict(minutes=7)))


class FeatureTests(unittest.TestCase):
    def test_program_all_outputs_and_inherited_policy(self):
        program = sample()
        program["rules"].update(
            allow="signedIn or not endswith(host, '.net')",
            message="'Review ' + path[1:5].lower() if query == 'q=9' else 'Sign in'",
            minutes="min(1440, minutes + 10) if signedIn else minutes",
            capacity="capacity // 2 if startswith(url.lower(), 'https://example.org') else capacity",
            maxClicks="int(query[2:]) * 3 if query.startswith('q=') else 0",
            code="value.strip().upper() if len(value.strip()) == 8 else ''")
        signed = dict(allow=True, message="Review docs", minutes=55, capacity=350,
                      maxClicks=27, allowPause=True, code="ABCD1234")
        guest = dict(allow=False, message="Sign in", minutes=45, capacity=700,
                     maxClicks=0, allowPause=False, code="")
        program["tests"][0]["expect"] = signed
        program["tests"][1]["expect"] = guest
        self.assertEqual(validate(program), program)
        self.assertEqual(apply(program), signed)
        self.assertEqual(apply(program, OTHER, "", False), guest)
        reports = run_tests(program, 45, 700)
        self.assertEqual(len(reports), 4)
        self.assertTrue(all(r["passed"] for r in reports), reports)
        self.assertEqual(apply(sample()), dict(allow=True, message="", minutes=45, capacity=700,
                                              maxClicks=0, allowPause=True, code=""))

    def test_primitive_operations_and_short_circuit(self):
        cases = {
            "value.strip()[::-1].replace('4', '5', 1)": "5321dCbA",
            "value.lower().strip().removeprefix('ab').removesuffix('34')": "cd12",
            "path.strip('/').replace('/', '-').casefold().title()": "Docs-Abc",
            "'x' * 2 + 2 * 'a'": "xxaa",
            "str(1 < len(path) <= 20 and 'ABC' in path and '?' not in query)": "True",
            "str(abs(-17) % 5 + max(3, +2))": "5",
            "str(value.find('A') + value.rfind('4') + path.count('/'))": "11",
            "str(not value.strip().isdigit() and value.strip().isalnum())": "True",
            "str(query[-1].isdecimal() and host.isascii() and host.islower())": "True",
            "str(path[-1].isalpha() and path[-1].isupper() and value[0].isspace())": "True",
            "value.lstrip().rstrip().capitalize()": "Abcd1234",
            "value or path[999]": " AbCd1234 ",
            "'a' if signedIn else str(1 // 0)": "a",
        }
        for expression, answer in cases.items():
            with self.subTest(expression=expression):
                self.assertEqual(apply(sample("message", expression, answer, ""))["message"], answer)

    def test_no_interpreter_or_dynamic_object_access_even_in_unused_branch(self):
        for expression in ("unknown", "str.__class__", "host.upper", "host.__str__()",
                           "host.format(value)", "host.encode()", "len(value, extra=True)",
                           "value.split('/')[0]", "host[0].__class__.__name__", "open(value)",
                           "getattr(value, 'lower')()", "__import__('math')", "(lambda: True)()",
                           "f'{value}'", "[k for k in url]", "{}", "value := 'x'", "b'abc'",
                           "str(2 ** 40)", "str(1 << 8)", "str(1.5)", "'%s' % value",
                           "str(None)", "str(3 / 2)", "str(True + 1)", "value[False]",
                           "str(len(*value))", "str('a' < 9)", "'\\x00'"):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                validate(sample("message", "'ok' if signedIn else (" + expression + ")", "ok", "ok"))

    def test_size_and_type_limits_before_execution(self):
        for expression in (" " * 513, "value" + " + 'a'" * 28, "'a'" + " + ''" * 17,
                           "str(1000000001)", "value if signedIn else 1", "str('a' * 'b')"):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                validate(sample("message", expression, "x", "x"))
        for key, expression, wrong in (("allow", "1", 1), ("allowPause", "1", 1),
                                       ("code", "'toolong00'", "toolong00"), ("code", "'1234567é'", "1234567é"),
                                       ("minutes", "1441", 1441), ("capacity", "0", 0),
                                       ("maxClicks", "100001", 100001), ("message", "'x'", "x" * 161)):
            with self.subTest(key=key, wrong=wrong), self.assertRaises(ValueError):
                validate(sample(key, expression, wrong, wrong))

    def test_fail_closed_on_expansion_and_runtime_errors(self):
        for expression in ("value * 1000000000", "1000000000 * value", "url * len(url) * 200",
                           "url.replace('', 'X' * 2048)", "str(1000000000 * 1000000000)",
                           "str(int('123456789012'))", "str(1 % 0)", "str(3 // 0)",
                           "value[::0]", "value[999]", "value * 20"):
            with self.subTest(expression=expression):
                program = sample("message", expression, "x", "y")
                with self.assertRaises(ValueError):
                    apply(program)
                self.assertFalse(run_tests(program, 60, 1024)[0]["passed"])
        with self.assertRaises(ValueError):
            apply(sample("code", "value", "ABCD1234", ""))

    def test_schema_coverage_and_input_limits(self):
        first, second = sample()["tests"]
        for change in (dict(field="<tag>"), dict(field="x" * 46), dict(field=""),
                       dict(rules={}), dict(rules={"redirect": "url"}), dict(extra="x"),
                       dict(tests=[first]), dict(tests=[first, first]), dict(tests=[first] * 13),
                       dict(tests=[first | {"signedIn": 1}, second]),
                       dict(tests=[first | {"url": "http://example.org"}, second]),
                       dict(tests=[first | {"value": "x" * 257}, second]),
                       dict(tests=[first | {"expect": {"allowPause": 1}}, second]),
                       dict(tests=[first | {"expect": {}}, second]),
                       dict(rules={"allowPause": "signedIn", "message": "'hello'"})):
            with self.subTest(keys=list(change)), self.assertRaises(ValueError):
                validate(sample() | change)
        for url in ("//example.org", "https://user@example.org", "https://example.org:8080",
                    "https://127.0.0.1", "https://[", "https://example.org/" + "a" * 2048):
            with self.assertRaises(ValueError):
                apply(sample(), url)
        for args in ((URL, "", 1), (URL, None, False), (URL, "x" * 257, True)):
            with self.assertRaises(ValueError):
                apply(sample(), *args)
        with self.assertRaises(ValueError):
            evaluate(sample(), URL, "", True, True, 700)

    def test_anonymous_creator_features_cannot_pass_or_run(self):
        for program in [sample("allowPause", "not signedIn", False, True),
                        sample("code", "'' if signedIn else 'Guest123'", "", "Guest123")]:
            self.assertFalse(run_tests(program, 45, 700)[-2]["passed"])
            with self.assertRaises(ValueError):
                apply(program, signed=False)

    def test_observable_change_and_independent_guards(self):
        no_op = sample("minutes", "minutes", 45, 45)
        self.assertFalse(run_tests(no_op, 45, 700)[-1]["passed"])
        mismatch = sample("allowPause", "signedIn", False, False)
        self.assertFalse(run_tests(mismatch, 45, 700)[0]["passed"])
        program = sample("message", "path[1]", "D", "T")
        program["tests"][1]["url"] += "Test"
        reports = run_tests(program, 45, 700)
        self.assertTrue(reports[0]["passed"] and reports[1]["passed"])
        self.assertFalse(reports[-2]["passed"])

    def test_example_changes_or_equivalent_rewrites_are_not_new_behavior(self):
        prior = sample()
        candidate = sample()
        candidate["tests"].reverse()
        self.assertTrue(same_rules(candidate, prior))
        candidate["rules"]["allowPause"] = "not not signedIn"
        self.assertFalse(same_rules(candidate, prior))
        reports = run_tests(candidate, 45, 700, prior)
        self.assertTrue(all(row["passed"] for row in reports[:-1]))
        self.assertFalse(reports[-1]["passed"])

    def test_removing_an_override_is_observable_even_on_a_path_missing_from_new_examples(self):
        prior = scoped("7 if path.startswith('/trial/') else minutes")
        candidate = scoped("minutes")
        candidate["tests"][0].update(url="https://example.com/guide", expect=dict(minutes=60))
        self.assertFalse(run_tests(candidate, 60, 1024)[-1]["passed"])
        self.assertTrue(all(row["passed"] for row in run_tests(candidate, 60, 1024, prior)))
        self.assertTrue(_patch(candidate).startswith("--- /dev/null\n"))
        diff = _patch(candidate, prior)
        self.assertTrue(diff.startswith("--- a/shortener-rules.json\n"))
        self.assertIn('''-    "minutes": "7 if path.startswith('/trial/') else minutes"''', diff)
        self.assertIn('+    "minutes": "minutes"', diff)

    def test_new_rule_must_stay_safe_on_previous_inputs(self):
        prior = sample()
        candidate = sample("message", "path[1]", "D", "T")
        candidate["tests"][1]["url"] += "Test"
        # Restrict the failure to the old host so the default guard still passes.
        candidate["rules"]["message"] = "path[1] if host == 'example.net' else 'D'"
        self.assertTrue(all(row["passed"] for row in run_tests(candidate, 45, 700)))
        self.assertFalse(run_tests(candidate, 45, 700, prior)[-2]["passed"])


if __name__ == "__main__":
    unittest.main()
