"""Synthetic proposals, real disposable Java products. No site, account, or provider."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import features
import intent_checks


ROOT = Path(__file__).resolve().parents[2]
POLICY = dict(minutes=60, capacity=1024)
CAMPAIGN = ("Set new links whose path starts with /sale/ to expire after 2 minutes, "
            "show the creator the message 'Campaign link ready', and leave other links unchanged.")


def proposal(rules, expect):
    return dict(policy=POLICY.copy(), program=dict(field="", rules=rules, tests=[
        dict(url="https://example.org/sale/example", signedIn=signed, value="", expect=expect)
        for signed in (True, False)]))


def campaign(minutes, fallback="minutes"):
    rules = dict(minutes=f"{minutes} if path.startswith('/sale/') else {fallback}",
                 message="'Campaign link ready' if path.startswith('/sale/') else ''")
    return proposal(rules, dict(minutes=minutes, message="Campaign link ready"))


class IntentChecks(unittest.TestCase):
    def test_informal_requests_have_the_same_contract_as_the_saved_trial_request(self):
        original = ("Set new links whose path starts with /trial/ to expire after 7 minutes "
                    "and leave other links unchanged.")
        wanted = intent_checks.derive(original, POLICY)
        self.assertTrue(wanted["complete"])
        self.assertEqual([row["expected"]["minutes"] for row in wanted["cases"]], [7, 7, 7, 60, 60, 60])
        for wording in (
            "please make links under trial/ last 7 mins",
            "Could you make links starting with '/trial/' expire in seven minutes?",
            "Expire new links under /trial/ after 7 min",
            "URLs whose path begins with /trial/ should exprie after 7 mintues.",
            "Click Generate & test once. Links under /trial/ should last 7mins. "
            "Wait for Review before applying. Then click **Apply to shortener**.",
        ):
            with self.subTest(wording=wording):
                self.assertEqual(intent_checks.interpret(wording), original)
                self.assertEqual(intent_checks.derive(wording, POLICY), wanted)

    def test_natural_controls_round_trip_without_altering_literal_text(self):
        for wording, value in (
            ("Links starting with /Offers/ should expire in seven minutes", {"minutes": 7}),
            ("Can you make links last for 2 hrs?", {"minutes": 120}),
            ("Set the link ttl to 3 mins and only store twelve links", {"minutes": 3, "capacity": 12}),
            ("Cap storage at ten links", {"capacity": 10}),
            ("Allow up to five clicks per short link", {"maxClicks": 5}),
            ("Links should expire after 3 clicks", {"maxClicks": 3}),
            ('Make links under /Offers/ last 5 mins, show the message "Go  NOW! 7 mintues."',
             {"minutes": 5, "message": "Go  NOW! 7 mintues."}),
        ):
            with self.subTest(wording=wording):
                canonical = intent_checks.interpret(wording)
                self.assertIsNotNone(canonical)
                intent = intent_checks.derive(wording, POLICY)
                self.assertEqual(intent, intent_checks.derive(canonical, POLICY))
                self.assertTrue(intent["complete"])
                self.assertEqual(intent["changes"], sorted(value))
                for key, expected in value.items():
                    self.assertEqual(intent["cases"][0]["expected"][key], expected)
                if "/Offers/" in wording:
                    self.assertIn("/Offers/", intent["cases"][0]["url"])

    def test_no_guessing_on_doubtful_counts_scopes_negations_or_extra_instructions(self):
        for wording in (
            "Don't make links expire in 7 minutes.",
            "Links under /Offers/ should not expire in seven minutes",
            "Make links under //trial/ last 7 min",
            "Make links under /trial/ last sevn mins",
            "Make links last 0 mins", "Make links last 25 hrs", "Make links last 1.5 hours",
            "Set the TTL to 8 mins and the TTL to 20 mins",
            "Only store 2049 links", "Allow 100001 clicks per link",
            "Make links last seven minutes except for signed-in users.",
            "Click Generate & test. Make links last 7 min. Send users an email.",
            "Click Apply to shortener. Make links last 7 min. Make links last 9 min.",
        ):
            with self.subTest(wording=wording):
                self.assertIsNone(intent_checks.interpret(wording))
                self.assertFalse(intent_checks.derive(wording, POLICY)["complete"])
        self.assertIsNone(intent_checks.interpret("Make links last 7 min.", ["Only when signed in."]))

    def verify(self, intent, plan, status):
        self.assertTrue(all(c["passed"] for c in features.run_tests(plan["program"], **POLICY)))
        before = json.dumps([intent, plan])
        result = intent_checks.verify(ROOT, plan, intent)
        self.assertEqual(result["status"], status, result)
        self.assertEqual(before, json.dumps([intent, plan]))
        self.assertLess(len(json.dumps(result)), 12000)
        return result["checks"]

    def test_self_consistent_twenty_minute_proposal_fails_two_minute_request(self):
        intent = intent_checks.derive(CAMPAIGN, POLICY)
        rows = self.verify(intent, campaign(20), "failed")
        contradictions = [row for row in rows if not row["passed"]]
        self.assertEqual([(r["expected"]["minutes"], r["actual"]["minutes"]) for r in contradictions],
                         [(2, 20)] * 3)

    def test_clarification_retains_original_lifetime_and_requires_confirmation(self):
        request = "Set link lifetime to 2 minutes."
        intent = intent_checks.derive(request, POLICY, ["Apply to everyone."])
        self.assertEqual(intent, intent_checks.derive(request + " Apply to everyone.", POLICY))
        self.assertEqual(intent, intent_checks.derive("Change link lifetime.", POLICY, [request]))
        rows = self.verify(intent, proposal(dict(minutes="20"), dict(minutes=20)), "failed")
        self.assertEqual([(row["expected"]["minutes"], row["actual"]["minutes"]) for row in rows[1:]],
                         [(2, 20), (2, 20)])
        self.verify(intent, proposal(dict(minutes="2"), dict(minutes=2)), "confirmation")

    def test_polite_trial_request_preserves_quoted_message_and_path_case(self):
        message = "Trial Ready. Start NOW!"
        request = (f'Please set new links whose path starts with /trial/ to expire after 7 minutes, '
                   f'show the creator the message "{message}", and leave other links unchanged.')
        rules = dict(minutes="7 if path.startswith('/trial/') else minutes",
                     message=f"{message!r} if path.startswith('/trial/') else ''")
        plan = proposal(rules, dict(minutes=7, message=message))
        for case in plan["program"]["tests"]:
            case["url"] = "https://example.com/trial/example"
        intent = intent_checks.derive(request, POLICY)
        self.verify(intent, plan, "verified")
        mixed = intent_checks.derive(request.replace("/trial/", "/TrIaL/") + " Notify sales.", POLICY)
        self.assertFalse(mixed["complete"])
        self.assertIn("/TrIaL/", mixed["cases"][0]["url"])
        self.assertEqual(mixed["cases"][0]["expected"]["message"], message)
        self.assertEqual(mixed["cases"][0]["expected"]["minutes"], 7)

    def test_prefix_includes_both_identities_excludes_nested_paths_and_query(self):
        intent = intent_checks.derive(CAMPAIGN, POLICY)
        rows = self.verify(intent, campaign(2), "verified")
        self.assertIn("/sale/boots", rows[2]["name"])
        self.assertEqual([row["actual"]["minutes"] for row in rows[1:]], [2, 2, 2, 60, 60, 60])
        self.assertEqual([row["actual"]["message"] for row in rows[1:]],
                         ["Campaign link ready"] * 3 + [""] * 3)
        self.assertTrue(all(row["actual"]["headThenGets"] == [302, 302] for row in rows[1:]))

    def test_unrelated_catalog_change_is_a_contradiction(self):
        intent = intent_checks.derive(CAMPAIGN, POLICY)
        rows = self.verify(intent, campaign(2, "20"), "failed")
        self.assertTrue(any("/catalog" in row["name"] and not row["passed"] for row in rows))

    def test_click_limit_exercises_head_and_first_excess_get(self):
        intent = intent_checks.derive("Limit each short link to 2 clicks.", POLICY)
        rows = self.verify(intent, proposal(dict(maxClicks="2"), dict(maxClicks=2)), "verified")
        for row in rows[1:]:
            self.assertEqual(row["actual"]["headThenGets"], [302, 302, 302, 410])
            self.assertEqual(row["actual"]["minutes"], 60)

    def test_lifetime_and_storage_are_exercised_together(self):
        intent = intent_checks.derive("Make short links expire after 17 minutes and limit storage to 2 links.", POLICY)
        rows = self.verify(intent, proposal(dict(minutes="17", capacity="2"), dict(minutes=17, capacity=2)),
                           "verified")
        self.assertEqual(rows[1]["actual"]["minutes"], 17)
        self.assertEqual(rows[-1]["actual"]["statuses"], [503])

    def test_vague_request_reports_observations_but_requires_confirmation(self):
        intent = intent_checks.derive("Make links safer", POLICY)
        rows = self.verify(intent, proposal(dict(minutes="10"), dict(minutes=10)), "confirmation")
        self.assertEqual(rows[1]["actual"]["minutes"], 10)
        self.assertNotIn("minutes", rows[1]["expected"])

    def test_an_access_rule_can_refuse_a_guest_without_claiming_semantic_coverage(self):
        intent = intent_checks.derive("Require an account to create a link.", POLICY)
        plan = proposal(dict(allow="signedIn"), dict(allow=True))
        plan["program"]["tests"][1]["expect"] = dict(allow=False)
        rows = self.verify(intent, plan, "confirmation")
        self.assertEqual([row["actual"]["status"] for row in rows[1:]], [422, 201])

    def test_preserves_prior_product_rules_on_unaffected_paths(self):
        previous = proposal(dict(minutes="30"), dict(minutes=30))["program"]
        intent = intent_checks.derive(CAMPAIGN, dict(POLICY, program=previous))
        rows = self.verify(intent, campaign(2, "30"), "confirmation")
        self.assertEqual(rows[-1]["actual"]["minutes"], 30)

    def test_prefix_override_cannot_certify_an_unprobed_prior_expression(self):
        previous = proposal(dict(minutes="5 if path.startswith('/vip/') else minutes"), dict(minutes=60))
        intent = intent_checks.derive(CAMPAIGN, dict(POLICY, program=previous["program"]))
        self.verify(intent, campaign(2), "confirmation")

    def test_unparsed_clause_is_never_silently_accepted(self):
        unresolved = intent_checks.derive(CAMPAIGN + " Notify sales.", POLICY)
        self.assertFalse(unresolved["complete"])
        self.assertEqual(unresolved["cases"], intent_checks.derive(CAMPAIGN, POLICY)["cases"])
        self.verify(unresolved, campaign(20), "failed")
        self.assertFalse(intent_checks.derive("Set a limit of 4 clicks.", POLICY)["complete"])
        self.assertTrue(intent_checks.derive("Set a limit of 4 clicks per link.", POLICY)["complete"])
        self.assertFalse(intent_checks.derive("Limit each short link to 100000 clicks.", POLICY)["complete"])
        self.assertEqual(intent_checks.derive("Set link lifetime to 2 hours.", POLICY)
                         ["cases"][0]["expected"]["minutes"], 120)

    def test_worker_failure_prevents_verification(self):
        with patch("server.Product", side_effect=OSError):
            result = intent_checks.verify(ROOT, campaign(2), intent_checks.derive(CAMPAIGN, POLICY))
        self.assertEqual(result["status"], "unavailable")


if __name__ == "__main__":
    unittest.main(verbosity=2)
