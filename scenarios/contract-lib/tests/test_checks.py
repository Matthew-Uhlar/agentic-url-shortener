"""The HTTP checks against a stdlib stub: a correct stub passes, a deliberate bug fails."""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import checks  # noqa: E402
import stub_server  # noqa: E402
from client import Client  # noqa: E402


def run(stage, bugs=(), **profile):
    server = stub_server.start(stage, bugs)
    try:
        client = Client(tcp=("127.0.0.1", server.server_address[1]), timeout=5)
        return checks.run_checks(client, **profile)
    finally:
        server.shutdown()
        server.server_close()


def failed(results):
    return {r["id"] for r in results if r["result"] != "pass"}


class CheckTests(unittest.TestCase):
    def test_stage1_correct_stub_passes(self):
        results = run(1, stages=[1])
        self.assertEqual(failed(results), set())
        self.assertGreaterEqual(len(results), 20)
        self.assertTrue(all(r["stage"] == 1 for r in results))

    def test_stage1_missing_cache_control_fails_only_redirect_checks(self):
        results = run(1, ["no_cache_control"], stages=[1])
        self.assertEqual(failed(results), {"s1.redirect_302", "s1.http_scheme_accepted"})
        reasons = {r["reason"] for r in results if r["result"] == "fail"}
        self.assertEqual(reasons, {"GET /{code}: Cache-Control lacks no-store"})

    def test_stage2_metadata_counting_as_click_is_caught(self):
        self.assertEqual(failed(run(2, stages=[1, 2])), set())
        self.assertIn("s2.metadata_and_404_record_no_click",
                      failed(run(2, ["count_metadata"], stages=[1, 2])))

    def test_stage3_full_and_policy_only_profiles(self):
        self.assertEqual(failed(run(3, stages=[1, 2, 3], expiry=True)), set())
        policy = run(3, ["no_expiry"], stages=[1, 2, 3], policy_only=True)
        self.assertEqual(failed(policy), set())
        ids = {r["id"] for r in policy}
        self.assertIn("s3.expiry_not_required", ids)
        self.assertIn("s3.declined_expiry_absent", ids)
        self.assertFalse(any(i.startswith(("s3.expired", "s3.valid_expiry", "s3.invalid_expiry"))
                             for i in ids))

    def test_policy_only_rejects_an_implementation_of_the_declined_expiry(self):
        self.assertEqual(failed(run(3, stages=[1, 2, 3], policy_only=True)),
                         {"s3.declined_expiry_absent"})

    def test_expiry_with_another_offset_is_the_same_instant(self):
        self.assertEqual(failed(run(3, ["offset_expiry"], stages=[1, 2, 3], expiry=True)), set())

    def test_404_body_must_be_problem_json(self):
        bad = failed(run(1, ["text_404"], stages=[1]))
        self.assertIn("s1.unknown_code_404", bad)
        self.assertIn("s1.malformed_code_404", bad)

    def test_location_must_be_exactly_the_relative_path(self):
        self.assertIn("s1.create_201", failed(run(1, ["foreign_location"], stages=[1])))
        # The contract publishes `Location: /api/links/{code}`; an absolute form fails too.
        self.assertIn("s1.create_201", failed(run(1, ["absolute_location"], stages=[1])))

    def test_empty_404_body_fails(self):
        bad = failed(run(2, ["empty_404"], stages=[1, 2]))
        self.assertTrue({"s1.unknown_code_404", "s1.malformed_code_404",
                         "s2.stats_unknown_404"} <= bad)

    def test_delayed_writer_within_5s_passes_and_extra_click_fails(self):
        self.assertEqual(failed(run(2, ["slow_clicks"], stages=[1, 2])), set())
        bad = failed(run(2, ["double_click"], stages=[1, 2]))
        self.assertTrue({"s2.clicks_counted", "s2.referrer_host_only",
                         "s2.bad_referrer_still_redirects"} <= bad)

    def test_instant_parsing(self):
        a = checks.parse_instant("2026-01-01T12:00:00Z", "x")
        self.assertEqual(a, checks.parse_instant("2026-01-01T14:00:00+02:00", "x"))
        self.assertEqual(a, checks.parse_instant("2026-01-01T07:30:00.000000000-04:30", "x"))
        with self.assertRaises(checks.CheckFailed):
            checks.parse_instant("2026-01-01T12:00:00", "x")

    def test_storage_checks_need_trusted_db(self):
        ids = {i for i, _, _ in checks.select([1, 2], storage=True)}
        self.assertTrue({"s1.malformed_code_no_query", "s2.storage_referrer_host_only",
                         "s2.stats_window_30_days", "s2.recording_failure_keeps_redirect",
                         "s2.recording_latency_under_lock"} <= ids)
        bad = failed(run(2, stages=[1, 2], storage=True))
        self.assertIn("s2.stats_window_30_days", bad)  # no db in this run: fails, never passes

    def test_stage2_stub_fails_stage3_policy(self):
        bad = failed(run(2, stages=[1, 2, 3], policy_only=True))
        self.assertIn("s3.private_destination[169.254.169.254]", bad)
        self.assertIn("s3.redirect_loop[http://a.sho.rt/]", bad)
        self.assertFalse(any(i.startswith(("s1.", "s2.")) for i in bad))

    def test_unreachable_app_fails_every_check_with_short_reasons(self):
        client = Client(tcp=("127.0.0.1", 9), timeout=1)
        results = checks.run_checks(client, stages=[1])
        self.assertTrue(all(r["result"] == "fail" for r in results))
        self.assertTrue(all(len(r["reason"].encode()) <= 200 for r in results))

    def test_snippet_bounds_candidate_text(self):
        self.assertEqual(checks.snippet("\x00" + "a" * 100, 10), "?aaaaaaaaa...")


if __name__ == "__main__":
    unittest.main()
