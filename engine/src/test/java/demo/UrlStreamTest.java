package demo;

import java.util.Collections;
import java.util.List;

public final class UrlStreamTest {
    private static int assertions;

    public static void main(String[] args) {
        reasonsAndParity();
        formatCharactersAndAsciiHosts();
        orderedStream();
        boundsAndExpectations();
        localShortLinks();
        System.out.println("UrlStreamTest: " + assertions + " assertions passed.");
    }

    private static void reasonsAndParity() {
        var shortener = new ReviewerLinks();
        record Case(String input, String verdict, String code) {}
        for (var example : List.of(
                new Case("https://News.Example:443/a%20b?q=x#top", "allowed", "allowed"),
                new Case("https://news.example/café/😊", "allowed", "allowed"),
                new Case("https://elsewhere.example", "disallowed", "host_policy"),
                new Case("https://news.example.disallowed", "disallowed", "host_policy"),
                new Case("", "invalid", "blank"),
                new Case(" \t", "invalid", "blank"),
                new Case("http://elsewhere.example", "invalid", "scheme"),
                new Case("news.example/index", "invalid", "scheme"),
                new Case("https:wrong", "invalid", "host"),
                new Case("https://user:pass@news.example", "invalid", "credentials"),
                new Case("https://news.example:8080", "invalid", "port"),
                new Case("https://news.example:", "invalid", "port"),
                new Case("https://news.example/a b", "invalid", "syntax"),
                new Case("https://news.example/a%G1", "invalid", "encoding"),
                new Case("HTTPS://NEWS.EXAMPLE:443/a/./b", "invalid", "dot_segment"),
                new Case("https://news.example/a/%2e%2E", "invalid", "dot_segment"),
                new Case("https://elsewhere.example/../b", "invalid", "dot_segment"),
                new Case("https://news.example/a%0", "invalid", "encoding"),
                new Case("https://news.example/%0A", "invalid", "control"),
                new Case("https://news.example/a\rb", "invalid", "control"),
                new Case("https://news.example/" + ((char) 0xD800), "invalid", "encoding"),
                new Case("https://127.0.0.1/path", "invalid", "host"),
                new Case("https://news.example/" + "a".repeat(8193), "invalid", "length"),
                new Case("https://news.example/" + "ש".repeat(1500), "invalid", "length"))) {
            var decision = Destinations.inspect(example.input(), "news.example");
            equal(example.verdict(), decision.verdict());
            equal(example.code(), decision.reasonCode());
            require(!decision.reason().isBlank());
            var unfiltered = Destinations.inspect(example.input(), null);
            if (example.verdict().equals("invalid")) {
                try {
                    shortener.create(example.input());
                    throw new AssertionError("Expected creation rejection for " + example.code());
                } catch (IllegalArgumentException rejected) {
                    equal(unfiltered.reason(), rejected.getMessage());
                }
            } else {
                var created = shortener.create(example.input());
                equal(302, shortener.resolve(created.code()).status());
                // The stored canonical form gets the same verdict as the input in the stream and check paths.
                equal(decision, Destinations.inspect(created.destination(), "news.example"));
                equal(unfiltered, Destinations.inspect(created.destination(), null));
            }
        }
    }

    private static void formatCharactersAndAsciiHosts() {
        var store = new ReviewerLinks();
        for (int c : new int[] {0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0x2066, 0x2067, 0x2068, 0x2069,
                0x200E, 0x200F, 0x061C, 0x200B, 0xFEFF}) {
            for (String url : List.of("https://docs.example/a" + Character.toString(c) + "b",
                    "https://docs.example/?q=" + Character.toString(c), Character.toString(c) + "https://docs.example/")) {
                var decision = Destinations.inspect(url, null);
                equal("invalid", decision.verdict());
                equal("format", decision.reasonCode());
                equal("The URL contains an invisible formatting character, such as a bidirectional override.", decision.reason());
                try {
                    store.create(url);
                    throw new AssertionError("Created a link with U+" + Integer.toHexString(c));
                } catch (ReviewerLinks.Rejected rejected) {
                    equal("format", rejected.decision().reasonCode());
                }
            }
        }
        // Percent-encoded, the same characters are visible text and stay allowed.
        equal("allowed", Destinations.inspect("https://docs.example/a%E2%80%AEb", null).verdict());

        // Host policy folds ASCII case only: long s (U+017F) and Kelvin sign (U+212A) never match.
        equal("allowed", Destinations.inspect("https://DOCS.Example/", "docs.example").verdict());
        equal("allowed", Destinations.inspect("https://docs.example/", "DOCS.EXAMPLE").verdict());
        equal("disallowed", Destinations.inspect("https://docs.example/", "doc\u017F.example").verdict());
        equal("disallowed", Destinations.inspect("https://kit.example/", "\u212Ait.example").verdict());
        equal("host", Destinations.inspect("https://doc\u017F.example/", "docs.example").reasonCode());
        equal("host", Destinations.inspect("https://\u212Ait.example/", null).reasonCode());
        try {
            store.create("https://docs.example/guide", "doc\u017F.example");
            throw new AssertionError("Long s matched docs.example");
        } catch (ReviewerLinks.Rejected rejected) {
            equal("host_policy", rejected.decision().reasonCode());
        }
        require(!Destinations.isDnsName("doc\u017F.example") && !Destinations.isDnsName("\u212Ait.example"));
        require(Destinations.asciiEqualsIgnoreCase("Docs.Example", "docs.example"));
        require(!Destinations.asciiEqualsIgnoreCase("doc\u017F", "docs"));
        require(!Destinations.asciiEqualsIgnoreCase("\u212A", "k"));
        require(!Destinations.asciiEqualsIgnoreCase(null, "docs.example"));
    }

    private static void orderedStream() {
        var inputs = List.of("https://one.example/a", "", "https://two.example/?q=1", "https://one.example/a");
        String report = UrlStream.evaluate(inputs, "one.example", List.of("allowed", "allowed", "", "allowed"));
        require(report.contains("\"total\":4"));
        require(report.contains("\"allowed\":2"));
        require(report.contains("\"invalid\":1"));
        require(report.contains("\"disallowed\":1"));
        require(report.contains("\"graded\":3"));
        require(report.contains("\"matched\":2"));
        require(report.contains("\"expected\":\"allowed\",\"matched\":false"));
        int first = report.indexOf("\"input\":\"https://one.example/a\"");
        int second = report.indexOf("\"input\":\"\"");
        int third = report.indexOf("\"input\":\"https://two.example/?q=1\"");
        int last = report.lastIndexOf("\"input\":\"https://one.example/a\"");
        require(first >= 0 && first < second && second < third && third < last);
        String dots = UrlStream.evaluate(List.of("https://one.example/a/../b"), "one.example");
        require(dots.contains("\"verdict\":\"invalid\",\"reasonCode\":\"dot_segment\""));
        var unfiltered = UrlStream.evaluate(inputs, "");
        require(unfiltered.contains("\"allowed\":3"));
        require(unfiltered.contains("\"disallowed\":0"));
        require(unfiltered.contains("\"graded\":0"));
    }

    private static void boundsAndExpectations() {
        String prefix = "https://example.com/";
        String exact = prefix + "a".repeat(2048 - prefix.length());
        equal("allowed", Destinations.inspect(exact, null).verdict());
        equal("length", Destinations.inspect(exact + "a", null).reasonCode());
        String encodedExact = prefix + "a".repeat(2048 - prefix.length() - 6) + "é";
        equal("allowed", Destinations.inspect(encodedExact, null).verdict());
        equal("length", Destinations.inspect(encodedExact + "a", null).reasonCode());
        require(UrlStream.evaluate(Collections.nCopies(32, ""), null).contains("\"invalid\":32"));
        rejects(() -> UrlStream.evaluate(List.of(), null));
        rejects(() -> UrlStream.evaluate(Collections.nCopies(33, ""), null));
        rejects(() -> UrlStream.evaluate(List.of("https://example.com"), "https://example.com"));
        rejects(() -> UrlStream.evaluate(List.of("https://example.com"), "example.com:443"));
        rejects(() -> UrlStream.evaluate(List.of("https://example.com"), "example.com.", List.of("allowed")));
        rejects(() -> UrlStream.evaluate(List.of(""), null, List.of("unknown")));
        rejects(() -> UrlStream.evaluate(List.of(""), null, List.of()));
        rejects(() -> UrlStream.evaluate(Collections.singletonList(null), null));
    }

    /** This server's own http short link is resolved to its https destination; every near miss stays invalid. */
    private static void localShortLinks() {
        var clock = new java.time.Clock() {
            java.time.Instant now = java.time.Instant.parse("2026-01-15T12:00:00Z");
            @Override public java.time.ZoneId getZone() { return java.time.ZoneOffset.UTC; }
            @Override public java.time.Clock withZone(java.time.ZoneId zone) { return this; }
            @Override public java.time.Instant instant() { return now; }
        };
        var store = new ReviewerLinks(clock, java.time.Duration.ofHours(1), 8);
        var local = new UrlStream.LocalLinks("127.0.0.1:8765", store);
        String code = store.create("https://docs.example/guide?q=1").code();
        String expired = store.create("https://support.example/old").code();
        String own = "http://127.0.0.1:8765/s/" + code;
        equal(code, local.code(own));
        equal(own, local.shortUrl(code));

        var tested = UrlStream.test(own, "docs.example", local);
        equal(new ReviewerLinks.Resolution(302, "https://docs.example/guide?q=1"), tested.redirect());
        equal(new Destinations.Decision("allowed", "allowed", "Local short link \u2192 https://docs.example/guide?q=1. "
            + "The URL satisfies the HTTPS destination rules and matches docs.example."), tested.decision());
        equal(new Destinations.Decision("disallowed", "host_policy", "Local short link \u2192 https://docs.example/guide?q=1. "
            + "The URL is valid HTTPS but the rule allows only support.example."), UrlStream.test(own, "support.example", local).decision());
        equal(new Destinations.Decision("invalid", "short_link_missing", "This server has no short link with this code (404)."),
            UrlStream.test("http://127.0.0.1:8765/s/absent00", null, local).decision());

        // Near misses: other scheme case, port, host, query, fragment, code shape, path, and no server context.
        for (String miss : List.of("HTTP://127.0.0.1:8765/s/" + code, "http://127.0.0.1:8766/s/" + code,
                "http://localhost:8765/s/" + code, "http://127.0.0.2:8765/s/" + code, own + "?x=1", own + "#top",
                "http://127.0.0.1:8765/s/" + code + "9", "http://127.0.0.1:8765/s/abc", "http://127.0.0.1:8765/s/abc-defg",
                "http://127.0.0.1:8765/t/" + code, "http://user@127.0.0.1:8765/s/" + code, "http://docs.example/s/" + code)) {
            require(local.code(miss) == null);
            var decision = UrlStream.test(miss, null, local);
            require(decision.redirect() == null);
            equal(Destinations.inspect(miss, null), decision.decision());
            equal("invalid", decision.decision().verdict());
        }
        equal("scheme", UrlStream.test("http://127.0.0.1:8766/s/" + code, null, local).decision().reasonCode());
        equal("scheme", UrlStream.test(own, null, null).decision().reasonCode());
        equal("host", UrlStream.test("https://127.0.0.1:8765/s/" + code, null, local).decision().reasonCode());

        // The https-only rule for stored destinations is unchanged: a local short link cannot be shortened.
        try {
            store.create(own);
            throw new AssertionError("Created a link to a local short link");
        } catch (ReviewerLinks.Rejected rejected) {
            equal("scheme", rejected.decision().reasonCode());
        }

        clock.now = clock.now.plus(java.time.Duration.ofHours(1));
        String report = UrlStream.evaluate(List.of(own, "http://docs.example/x"), "docs.example", List.of("invalid", "invalid"),
            local, List.of(expired));
        equal("{\"allowed\":0,\"invalid\":3,\"disallowed\":0,\"total\":3,\"results\":["
            + "{\"input\":\"" + own + "\",\"verdict\":\"invalid\",\"reasonCode\":\"short_link_expired\","
            + "\"reason\":\"This local short link has expired (410), so it no longer points to a destination.\","
            + "\"redirectStatus\":410,\"destination\":\"\",\"expected\":\"invalid\",\"matched\":true},"
            + "{\"input\":\"http://docs.example/x\",\"verdict\":\"invalid\",\"reasonCode\":\"scheme\","
            + "\"reason\":\"Use an absolute URL beginning with https://.\",\"expected\":\"invalid\",\"matched\":true}],"
            + "\"links\":[{\"input\":\"http://127.0.0.1:8765/s/" + expired + "\",\"verdict\":\"invalid\","
            + "\"reasonCode\":\"short_link_expired\",\"reason\":\"This local short link has expired (410), so it no longer points to a destination.\","
            + "\"redirectStatus\":410,\"destination\":\"\"}],\"graded\":2,\"matched\":2}", report);

        // Session links do not count against the 32 manual rows, and may stand alone.
        String fresh = new ReviewerLinks().create("https://docs.example/a").code();
        var freshLocal = new UrlStream.LocalLinks("127.0.0.1:1", new ReviewerLinks());
        require(UrlStream.evaluate(Collections.nCopies(32, ""), null, null, freshLocal, Collections.nCopies(40, fresh))
            .contains("\"total\":72"));
        require(UrlStream.evaluate(List.of(), null, null, freshLocal, List.of(fresh)).contains("\"reasonCode\":\"short_link_missing\""));
        rejects(() -> UrlStream.evaluate(List.of(), null, null, freshLocal, List.of()));
        rejects(() -> UrlStream.evaluate(List.of(""), null, null, freshLocal, List.of("short")));
        rejects(() -> UrlStream.evaluate(List.of(""), null, null, null, List.of(fresh)));
        rejects(() -> UrlStream.evaluate(List.of(""), null, null, freshLocal, Collections.nCopies(1025, fresh)));
    }

    private static void rejects(Runnable action) {
        try {
            action.run();
        } catch (IllegalArgumentException expected) {
            assertions++;
            return;
        }
        throw new AssertionError("Expected validation error.");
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
