"""Exercise the main Java shortener through its private pipe. No network or accounts."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import unittest
from uuid import uuid4

from server import Product, ROOT


URL = "https://EXAMPLE.org:443/guide"
HOST = "example.org"
CANONICAL = "https://example.org/guide"


class ProductPolicyTests(unittest.TestCase):
    def setUp(self):
        # A fresh store keeps capacity assertions independent of test ordering.
        self.worker = Product(ROOT, "127.0.0.1:8765")
        self.addCleanup(self.worker.close)
        self.actor = str(uuid4())

    def create(self, minutes=60, capacity=1024, actor="", destination=URL, host=HOST):
        return self.worker.call("create", destination, host, actor, minutes, capacity)

    def code(self, reply):
        self.assertEqual(reply["status"], 201, reply)
        self.assertEqual(reply["body"], CANONICAL)
        path = reply["headers"]["Location"]
        self.assertRegex(path, r"^/s/[a-zA-Z0-9]{8}$")
        return path.removeprefix("/s/")

    def redirect(self, code, method="GET"):
        result = self.worker.call("resolve", code, method)
        self.assertEqual((result["status"], result["headers"], result["body"]),
                         (302, {"Location": CANONICAL}, ""))

    def count(self, actor):
        result = self.worker.call("stats", actor)
        self.assertEqual(result["status"], 200)
        return json.loads(result["body"])["redirects"]

    def mine(self, actor):
        result = self.worker.call("mine", actor)
        self.assertEqual(result["status"], 200)
        return json.loads(result["body"])["links"]

    def blocked(self, code, status, reason):
        for method in ("GET", "HEAD"):
            result = self.worker.call("resolve", code, method)
            self.assertEqual((result["status"], result["headers"], result["body"]), (status, {}, ""))
        checked = json.loads(self.worker.call("check", code, CANONICAL, "")["body"])
        self.assertEqual((checked["status"], checked["actualDestination"], checked["redirectMatches"]),
                         (status, "", False))
        stream = self.worker.call("stream", "", 0, 0, 1, code)
        item = json.loads(stream["body"])["links"][0]
        self.assertEqual((item["redirectStatus"], item["destination"], item["reasonCode"]),
                         (status, "", reason))

    def test_creator_pause_click_limits_and_reset(self):
        call = self.worker.call
        other = str(uuid4())
        code = self.code(call("create", URL, HOST, self.actor, 47, 2, 1, "true", "AzBy9876"))
        self.assertEqual(code, "AzBy9876")
        for actor, key in (("", code), (other, code), (self.actor, "notfound")):
            self.assertEqual(call("manage", actor, key, "pause")["status"], 404)
        self.assertEqual(self.mine(other), [])
        self.assertEqual(call("mine", "")["status"], 404)
        self.assertEqual(call("manage", self.actor, code, "remove")["status"], 400)
        item = dict(code=code, clicks=0, maxClicks=1, paused=True, allowPause=True)
        self.assertEqual(json.loads(call("manage", self.actor, code, "pause")["body"]), item)
        self.blocked(code, 423, "short_link_paused")
        self.assertEqual(call("create", "https://example.org/new", HOST, other,
                              10, 2, 0, "false", code)["status"], 409)
        self.assertEqual(self.mine(self.actor), [item])
        self.assertEqual(self.count(self.actor), 0)
        self.assertEqual(call("manage", self.actor, code, "resume")["status"], 200)
        self.redirect(code, "HEAD")
        self.assertTrue(json.loads(call("check", code, URL, "")["body"])["redirectMatches"])
        self.redirect(code)
        self.blocked(code, 410, "short_link_depleted")
        self.assertEqual(self.count(self.actor), 1)
        self.assertEqual(self.mine(self.actor), [item | dict(paused=False, clicks=1)])
        second = self.code(call("create", URL, HOST, self.actor, 20, 2, 0, "true", ""))
        self.assertEqual(call("manage", self.actor, second, "pause")["status"], 200)
        self.assertEqual(call("reset-features", "extra")["status"], 400)
        self.assertEqual(json.loads(call("reset-features")["body"]), {"reset": True})
        for key in (second, code):
            self.assertEqual(call("manage", self.actor, key, "pause")["status"], 404)
            self.redirect(key)
        self.assertEqual(self.count(self.actor), 3)
        self.assertEqual(self.mine(self.actor), [
            dict(code=second, clicks=1, maxClicks=0, paused=False, allowPause=False),
            dict(code=code, clicks=2, maxClicks=0, paused=False, allowPause=False)])

    def test_custom_code_validation_anonymous_limits_and_latest_twenty(self):
        call = self.worker.call
        for tail in ((1,), (0, "true"), (1, "true", "abcdefgh", "extra"),
                     ("01", "true", ""), (-1, "true", ""), (100001, "false", ""),
                     (0, "True", ""), (0, "1", ""), (0, "true", "aB+/1234"),
                     (0, "true", "abcdefg"), (0, "true", "abcdefghi")):
            self.assertEqual(call("create", URL, HOST, self.actor, 10, 1, *tail)["status"], 400)
        for actor in ("", "00000000-0000-0000-0000-000000000000", "not-an-actor"):
            self.assertEqual(call("create", URL, HOST, actor, 10, 1, 1, "true", "A1234567")["status"], 400)
        bad = call("create", "http://example.org", HOST, self.actor, 10, 1, 1, "true", "A1234567")
        self.assertEqual(bad["status"], 422)
        anon = self.code(call("create", URL, HOST, "", 10, 1, 1, "true", ""))
        self.assertEqual(call("manage", "", anon, "pause")["status"], 404)
        self.redirect(anon)
        self.blocked(anon, 410, "short_link_depleted")
        codes = [self.code(call("create", URL, HOST, self.actor, 10, 30, 100000, "false",
                                f"A{i:07d}")) for i in range(22)]
        self.assertEqual(call("manage", self.actor, codes[0], "pause")["status"], 404)
        mine = self.mine(self.actor)
        self.assertEqual([item["code"] for item in mine], codes[::-1][:20])
        self.assertTrue(all(set(row) == {"code", "clicks", "maxClicks", "allowPause", "paused"}
                            for row in mine))

    def test_policy_changes_then_default_lifetime_for_new_links(self):
        codes = []
        for minutes, actor in ((60, ""), (47, self.actor), (47, ""), (60, self.actor)):
            before = datetime.now(timezone.utc)
            result = self.create(minutes, 650, actor)
            after = datetime.now(timezone.utc)
            codes.append(self.code(result))
            expiry = datetime.fromisoformat(result["headers"]["Link-Expires-At"])
            issued = expiry - timedelta(minutes=minutes)
            self.assertTrue(before <= issued <= after)
        self.assertEqual(len(set(codes)), 4)
        for code in codes:
            self.redirect(code)

    def test_reduced_capacity_preserves_existing_links_across_accounts(self):
        first = self.code(self.create(47, 2, self.actor))
        second = self.code(self.create(47, 2))
        other = str(uuid4())
        for limit, actor in ((1, other), (2, ""), (2, self.actor)):
            self.assertEqual(self.create(1, limit, actor)["status"], 503)
        third = self.code(self.create(60, 1024, other))
        for code in (first, second, third):
            self.redirect(code)
        self.assertEqual((self.count(self.actor), self.count(other)), (1, 1))

    def test_only_successful_get_counts_for_the_creator(self):
        other = str(uuid4())
        first = self.code(self.create(actor=self.actor))
        second = self.code(self.create(actor=other))
        anonymous = self.code(self.create())
        self.redirect(first, "HEAD")
        self.redirect(anonymous)
        checked = self.worker.call("check", first, CANONICAL, "")
        self.assertTrue(json.loads(checked["body"])["redirectMatches"])
        self.assertEqual((self.count(self.actor), self.count(other)), (0, 0))
        self.redirect(first)
        self.redirect(first)
        self.redirect(second)
        self.assertEqual((self.count(self.actor), self.count(other)), (2, 1))

    def test_invalid_destinations_do_not_use_capacity(self):
        for destination, host in ((URL, "example.com"), ("http://example.org/", HOST),
                                  ("https://private.internal/", "private.internal"),
                                  ("https://localhost/", "localhost"), ("https://127.0.0.1/", "127.0.0.1")):
            with self.subTest(destination=destination):
                self.assertEqual(self.create(1, 1, self.actor, destination, host)["status"], 422)
        self.redirect(self.code(self.create(1, 1)))

    def test_invalid_policy_and_identity_fail_without_stopping_worker(self):
        for minutes, capacity in ((0, 1), (1, 0), (1441, 1), (1, 2049), ("1.0", 1), (1, -1), ("01", 2)):
            self.assertEqual(self.create(minutes, capacity)["status"], 400)
        for actor in ("not-a-uuid", "1-2-3-4-5", "A" * 36):
            self.assertEqual(self.create(actor=actor)["status"], 400)
        self.assertEqual(self.worker.call("create", URL, HOST, self.actor)["status"], 400)
        self.redirect(self.code(self.create(1, 1)))
        self.redirect(self.code(self.create(1440, 2048, self.actor)))

    def test_concurrent_create_requests_share_one_capacity(self):
        actors = ["", self.actor, str(uuid4())] * 3
        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(lambda actor: self.create(30, 3, actor), actors))
        self.assertEqual(sorted(r["status"] for r in replies), [201] * 3 + [503] * 6)
        codes = [self.code(r) for r in replies if r["status"] == 201]
        self.assertEqual(len(set(codes)), 3)
        for code in codes:
            self.redirect(code)


if __name__ == "__main__":
    unittest.main()
