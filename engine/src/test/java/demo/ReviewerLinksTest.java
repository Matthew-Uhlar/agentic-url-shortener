package demo;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

public final class ReviewerLinksTest {
    private static int assertions;

    public static void main(String[] args) throws Exception {
        destinationContract();
        lifecycle();
        canonicalStorage();
        sharedRedirectTargets();
        sweepOnCreate();
        preserveExpiredOnCapacityRefusal();
        featureLifecycle();
        concurrentClickLimit();
        sweepAfterClockChange();
        revalidateOnRead();
        rejectInvalidConfig();
        concurrentCreates();
        System.out.println("ReviewerLinksTest: " + assertions + " assertions passed.");
    }

    private static void destinationContract() {
        var store = new ReviewerLinks();
        for (String valid : List.of("https://www.example.com/news?key=a%20b#top", "https://example.org:443",
                "HTTPS://XN--BCHER-KVA.example/café", "https://sub.example.org")) {
            var link = store.create(valid);
            require(link.code().matches("[0-9A-Za-z]{8}"));
            equal(302, store.resolve(link.code()).status());
        }
        for (String invalid : List.of("", " /path", "https://", "//example.org", "http://example.org/",
                "https://example.org:0443", "https://example.org:", "https://example.org:0",
                "https://x@example.org", "https://@example.org", "https://example.org/a\rb", "https://example.org/a%0D",
                "https://example.org/a%0a", "https://example.org/a%00", "https://example.org/\\path",
                "https://127.0.0.1/", "https://[::1]/", "https://0x7f000001/", "https://example.org./", "https://ex_ample.org",
                "https://example.org/" + "a".repeat(8192))) {
            rejects(IllegalArgumentException.class, () -> store.create(invalid));
        }
        rejects(IllegalArgumentException.class, () -> store.create(null));
        require(Destinations.allowsHttps("https://DOCS.example:443", "docs.example"));
        require(!Destinations.allowsHttps("https://docs.example.other", "docs.example"));
        var unicode = store.create("https://www.example.org/café");
        equal("https://www.example.org/caf%C3%A9", store.resolve(unicode.code()).destination());
    }

    private static void lifecycle() {
        var clock = new MutableClock();
        var ttl = Duration.ofSeconds(10);
        var store = new ReviewerLinks(clock, ttl, 2);
        var first = store.create("https://one.example/dest?q=1#top");
        equal(clock.instant().plus(ttl), first.expiresAt());
        equal(new ReviewerLinks.Resolution(302, first.destination()), store.resolve(first.code()));
        clock.now = clock.now.plusSeconds(5);
        var second = store.create("https://two.example/guide");
        require(!first.code().equals(second.code()));
        rejects(IllegalStateException.class, () -> store.create("https://new.example"));
        equal(404, store.resolve("missing").status());
        equal(404, store.resolve(null).status());
        clock.now = first.expiresAt().minusNanos(1);
        equal(302, store.resolve(first.code()).status());
        clock.now = first.expiresAt();
        equal(new ReviewerLinks.Resolution(410, ""), store.resolve(first.code()));
        equal(new ReviewerLinks.Resolution(410, ""), store.resolve(first.code()));
        rejects(IllegalArgumentException.class, () -> store.create("bad"));
        equal(410, store.resolve(first.code()).status());
        var replacement = store.create("https://new.example/link");
        equal(404, store.resolve(first.code()).status());
        equal(302, store.resolve(second.code()).status());
        equal(302, store.resolve(replacement.code()).status());
        clock.now = second.expiresAt().plusSeconds(1);
        equal(410, store.resolve(second.code()).status());
        equal(302, store.resolve(replacement.code()).status());
    }

    private static void canonicalStorage() {
        var store = new ReviewerLinks();
        String[][] cases = {
            {"HTTPS://EXAMPLE.com:443/a/b", "https://example.com/a/b"},
            {"https://Docs.Example:443", "https://docs.example"},
            {"HTTPS://XN--BCHER-KVA.example/café?q=É#Top", "https://xn--bcher-kva.example/caf%C3%A9?q=%C3%89#Top"},
            {"https://docs.example/A%2Fb?Q=1&x=%41#F", "https://docs.example/A%2Fb?Q=1&x=%41#F"},
            {"https://docs.example/?", "https://docs.example/?"},
            {"https://docs.example/a/...b/..c?next=/../x#/./y", "https://docs.example/a/...b/..c?next=/../x#/./y"},
            {"https://docs.example/%252e%252e/x", "https://docs.example/%252e%252e/x"}};
        for (var row : cases) {
            equal(row[1], Destinations.canonical(row[0]));
            require(Destinations.isCanonical(row[1]));
            var link = store.create(row[0]);
            equal(row[1], link.destination());
            equal(new ReviewerLinks.Resolution(302, row[1]), store.resolve(link.code()));
        }
        require(!Destinations.isCanonical("HTTPS://EXAMPLE.com:443/a/b"));
        require(!Destinations.isCanonical("https://example.com/café"));
        for (String dot : List.of("HTTPS://EXAMPLE.com:443/a/../b", "https://example.com/./a", "https://example.com/a/.",
                "https://example.com/a/..", "https://example.com/.", "https://example.com/..", "https://example.com/a/%2e/b",
                "https://example.com/a/%2E%2E/b", "https://example.com/a/.%2e", "https://example.com/%2e%2E?q=1",
                "https://example.com/a//../b")) {
            var decision = Destinations.inspect(dot, null);
            equal("invalid", decision.verdict());
            equal("dot_segment", decision.reasonCode());
            equal("Remove '.' and '..' path segments, including the encoded forms %2e and %2E.", decision.reason());
            try {
                store.create(dot);
                throw new AssertionError("Stored a dot segment: " + dot);
            } catch (ReviewerLinks.Rejected rejected) {
                equal("dot_segment", rejected.decision().reasonCode());
            }
            rejects(IllegalArgumentException.class, () -> Destinations.canonical(dot));
        }
        // Dot segments are refused before the host policy, as every other invalid URL is.
        equal("dot_segment", Destinations.inspect("https://other.example/../x", "docs.example").reasonCode());
    }

    /**
     * The table verification/session-ui.cjs also replays through the reviewer page: a 302 is coherent
     * evidence only for a "canonical" target, the exact string the resolver may send in Location.
     */
    private static void sharedRedirectTargets() throws Exception {
        int canonical = 0;
        int rejected = 0;
        for (String line : Files.readAllLines(Path.of("verification/redirect-targets.tsv"))) {
            if (line.isBlank() || line.startsWith("#")) continue;
            String[] row = line.split("\t", 2);
            require(row.length == 2 && (row[0].equals("canonical") || row[0].equals("rejected")));
            boolean expected = row[0].equals("canonical");
            if (expected != Destinations.isCanonical(row[1])) throw new AssertionError("Shared redirect target " + line);
            assertions++;
            if (expected) {
                canonical++;
                equal(row[1], Destinations.canonical(row[1]));
            } else {
                rejected++;
            }
        }
        require(canonical >= 8 && rejected >= 20);
    }

    private static void sweepOnCreate() {
        var clock = new MutableClock();
        var store = new ReviewerLinks(clock, Duration.ofSeconds(10), 8);
        var old = store.create("https://one.example/a");
        var fresh = store.create("https://two.example/b");
        clock.now = old.expiresAt();
        equal(410, store.resolve(old.code()).status());
        rejects(IllegalArgumentException.class, () -> store.create("https://three.example/../c"));
        equal(410, store.resolve(old.code()).status());
        equal(2, store.size());
        store.create("https://three.example/c");
        equal(404, store.resolve(old.code()).status());
        equal(404, store.resolve(fresh.code()).status());
        equal(1, store.size());
    }

    private static void preserveExpiredOnCapacityRefusal() {
        var clock = new MutableClock();
        var store = new ReviewerLinks(clock, Duration.ofMinutes(10), 2);
        var old = store.create("https://one.example", null, Duration.ofMinutes(1), 2);
        var active = store.create("https://two.example");
        clock.now = old.expiresAt();
        rejects(IllegalStateException.class, () ->
                store.create("https://three.example", null, Duration.ofMinutes(2), 1));
        equal(410, store.resolve(old.code()).status());
        equal(302, store.resolve(active.code()).status());
        clock.now = active.expiresAt();
        store.create("https://three.example", null, Duration.ofMinutes(2), 1);
        equal(404, store.resolve(old.code()).status());
        equal(1, store.size());
    }

    private static void sweepAfterClockChange() {
        var clock = new MutableClock();
        var store = new ReviewerLinks(clock, Duration.ofSeconds(10), 3, false);
        var later = store.create("https://one.example");
        clock.now = clock.now.minusSeconds(5);
        var earlier = store.create("https://two.example");
        clock.now = earlier.expiresAt();
        store.create("https://three.example");
        equal(302, store.resolve(earlier.code()).status());
        clock.now = clock.now.plusNanos(1);
        store.create("https://four.example");
        equal(404, store.resolve(earlier.code()).status());
        equal(302, store.resolve(later.code()).status());
        equal(3, store.size());
    }

    private static void featureLifecycle() {
        var clock = new MutableClock();
        var store = new ReviewerLinks(clock, Duration.ofMinutes(5), 2);
        String actor = "42178e2c-0cf6-4e91-9a93-09692e87cae3";
        String code = "WksHp023";
        var link = store.create("https://one.example", null, Duration.ofMinutes(1), 2,
                                actor, 1, true, code);
        equal(code, link.code());
        var local = new UrlStream.LocalLinks("127.0.0.1:8765", store);
        var url = local.shortUrl(code);
        require(store.manage("", code, true) == null);
        require(store.manage(actor, code, true).paused());
        equal(new ReviewerLinks.Resolution(423, ""), store.follow(code).redirect());
        equal("short_link_paused", UrlStream.test(url, null, local).decision().reasonCode());
        equal(0L, store.mine(actor).getFirst().clicks());
        rejects(ReviewerLinks.CodeTaken.class, () -> store.create("https://two.example", null,
                Duration.ofMinutes(2), 2, actor, 0, false, code));
        require(!store.manage(actor, code, false).paused());
        equal(link.destination(), store.resolve(code).destination());
        equal(actor, store.follow(code).creator());
        equal(new ReviewerLinks.Resolution(410, ""), store.resolve(code));
        equal("short_link_depleted", UrlStream.test(url, null, local).decision().reasonCode());
        store.manage(actor, code, false);
        equal(new ReviewerLinks.Resolution(410, ""), store.follow(code).redirect());
        equal(1L, store.mine(actor).getFirst().clicks());
        store.resetFeatures();
        equal(new ReviewerLinks.Details(code, 1, 0, false, false), store.mine(actor).getFirst());
        require(store.manage(actor, code, true) == null);
        equal(302, store.resolve(code).status());
        var paused = store.create("https://two.example", null, Duration.ofMinutes(1), 2,
                                  actor, 0, true, "");
        store.manage(actor, paused.code(), true);
        clock.now = link.expiresAt();
        require(store.manage(actor, paused.code(), false) == null);
        store.resetFeatures();
        equal(new ReviewerLinks.Resolution(410, ""), store.resolve(paused.code()));
        equal(new ReviewerLinks.Resolution(410, ""), store.resolve(code));
        require(store.mine(actor).isEmpty());
        store.create("https://three.example");
        equal(404, store.resolve(code).status());
    }

    private static void concurrentClickLimit() throws Exception {
        var store = new ReviewerLinks();
        var code = store.create("https://one.example", null, Duration.ofHours(1), 1,
                                "", 3, true, "").code();
        try (var pool = Executors.newFixedThreadPool(6)) {
            var results = new ArrayList<Future<ReviewerLinks.Follow>>();
            for (int i = 0; i < 24; i++) results.add(pool.submit(() -> store.follow(code)));
            int successful = 0;
            for (var result : results) {
                var follow = result.get();
                equal("", follow.creator());
                if (follow.redirect().status() == 302) successful++;
                else equal(new ReviewerLinks.Resolution(410, ""), follow.redirect());
            }
            equal(3, successful);
        }
        require(store.manage("", code, true) == null);
        require(store.mine("").isEmpty());
    }

    private static void revalidateOnRead() {
        var store = new ReviewerLinks();
        for (String stored : List.of("https://docs.example/a\r\nSet-Cookie: x=1", "https://docs.example/a\r\n b",
                "https://docs.example/a\nb", "https://docs.example/café", "https://docs.example/a%0d%0aX: y",
                "HTTPS://DOCS.example:443/a", "https://docs.example/a/../b", "http://docs.example/", "")) {
            var injected = store.injectUncheckedForTest(stored);
            equal(new ReviewerLinks.Resolution(500, ""), store.resolve(injected.code()));
        }
    }

    private static void rejectInvalidConfig() {
        rejects(IllegalArgumentException.class, () -> new ReviewerLinks(Clock.systemUTC(), Duration.ZERO, 1));
        rejects(IllegalArgumentException.class, () -> new ReviewerLinks(Clock.systemUTC(), Duration.ofSeconds(-1), 1));
        rejects(IllegalArgumentException.class, () -> new ReviewerLinks(Clock.systemUTC(), Duration.ofHours(1), 0));
    }

    private static void concurrentCreates() throws Exception {
        int capacity = 24;
        var store = new ReviewerLinks(Clock.systemUTC(), Duration.ofMinutes(2), capacity);
        var codes = new HashSet<String>();
        try (var workers = Executors.newFixedThreadPool(4)) {
            var results = new ArrayList<Future<ReviewerLinks.Created>>();
            for (int i = 0; i < capacity; i++) {
                results.add(workers.submit(() -> store.create("https://example.org/test")));
            }
            for (var result : results) {
                var link = result.get();
                require(codes.add(link.code()));
                equal(link.destination(), store.resolve(link.code()).destination());
            }
        }
        rejects(IllegalStateException.class, () -> store.create("https://example.org/next"));
    }

    private static final class MutableClock extends Clock {
        Instant now = Instant.parse("2026-01-15T23:59:59Z");
        public ZoneId getZone() { return ZoneOffset.UTC; }
        public Clock withZone(ZoneId zone) { return Clock.fixed(now, zone); }
        public Instant instant() { return now; }
    }

    private static void rejects(Class<? extends RuntimeException> expected, Runnable action) {
        try {
            action.run();
        } catch (RuntimeException thrown) {
            require(expected.isInstance(thrown));
            return;
        }
        throw new AssertionError("Expected " + expected.getSimpleName());
    }

    private static void equal(Object expected, Object actual) {
        if (!expected.equals(actual)) throw new AssertionError("Expected " + expected + ", got " + actual);
        assertions++;
    }

    private static void require(boolean condition) {
        if (!condition) throw new AssertionError("Contract assertion " + (assertions + 1) + " failed.");
        assertions++;
    }
}
