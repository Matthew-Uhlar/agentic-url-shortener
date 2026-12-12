package demo;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

/** Standalone contract tests. Failures exit with a nonzero status without JVM assertion flags. */
public final class EngineTest {
    static final String DOCS = "docs.example";
    static final String SUPPORT = "support.example";
    static int assertions;

    public static void main(String[] args) throws Exception {
        shortenerContract();
        impactAndLineage();
        validationIsAtomic();
        midnightAndEndOfDay();
        concurrentRuns();
        reportEncodingAndFailures();
        System.out.println("EngineTest: " + assertions + " assertions passed.");
        ReviewerLinksTest.main(args);
        UrlStreamTest.main(args);
    }

    /** The store behind live redirects and the fixed suites, under the support.example host rule. */
    private static void shortenerContract() {
        var noon = Instant.parse("2026-01-15T12:00:00Z");
        var clock = new FixedClock(noon);
        var app = new ReviewerLinks(clock, Duration.ofMinutes(5), 8);
        String url = "https://SUPPORT.example:443/guide?q=hello#top";
        var first = app.create(url, SUPPORT);
        var next = app.create("https://support.example/next", SUPPORT);
        require(!first.code().equals(next.code()), "distinct codes for separate links");
        equal(Instant.parse("2026-01-15T12:05:00Z"), first.expiresAt());
        equal("https://support.example/guide?q=hello#top", first.destination());
        equal(new ReviewerLinks.Resolution(302, "https://support.example/guide?q=hello#top"), app.resolve(first.code()));
        clock.now = Instant.parse("2026-01-15T12:04:59.999999999Z");
        equal(302, app.resolve(first.code()).status());
        clock.now = Instant.parse("2026-01-15T12:05:00Z");
        equal(new ReviewerLinks.Resolution(410, ""), app.resolve(first.code()));
        clock.now = Instant.parse("2026-01-15T12:05:00.000000001Z");
        equal(410, app.resolve(first.code()).status());
        equal(404, app.resolve("absent00").status());
        rejected(app, null, "blank");
        for (String invalid : List.of("", "https://support.example@docs.example", "https://docs.example@support.example", "relative",
                "https://support.example:80", "https://support.example:", "https://support.example./trailing-dot",
                "http://support.example", "//support.example/x", "https://support.example/%ZZ",
                "https://support.example/a/../b", "https://support.example/a/%2E%2e/b")) {
            require(!Destinations.inspect(invalid, SUPPORT).reasonCode().equals("host_policy"), "invalid before host policy");
            rejected(app, invalid, Destinations.inspect(invalid, SUPPORT).reasonCode());
        }
        for (String elsewhere : List.of("https://docs.example/guide", "https://support.example.invalid",
                "https://bad.support.example")) {
            rejected(app, elsewhere, "host_policy");
        }
        equal(2, app.size());
        clock.now = noon.minusSeconds(60);
        var laterBoundary = new ReviewerLinks(clock, Duration.ofMinutes(1), 8, false);
        var stored = laterBoundary.create("https://docs.example/original");
        clock.now = noon;
        equal(new ReviewerLinks.Resolution(302, stored.destination()), laterBoundary.resolve(stored.code()));
        clock.now = noon.plusNanos(1);
        equal(410, laterBoundary.resolve(stored.code()).status());
    }

    private static void rejected(ReviewerLinks app, String destination, String reasonCode) {
        try {
            app.create(destination, SUPPORT);
        } catch (ReviewerLinks.Rejected expected) {
            equal(reasonCode, expected.decision().reasonCode());
            return;
        }
        throw new AssertionError("Expected rejection of " + destination);
    }

    private static final class FixedClock extends Clock {
        Instant now;
        FixedClock(Instant now) { this.now = now; }
        @Override public ZoneId getZone() { return ZoneOffset.UTC; }
        @Override public Clock withZone(ZoneId zone) { return Clock.fixed(now, zone); }
        @Override public Instant instant() { return now; }
    }

    private static void impactAndLineage() {
        var engine = new Engine();
        var baseline = engine.evaluate("12:00", "at", DOCS);
        equal(List.of("cutoff", "boundary", "host"), baseline.changed());
        equal(0, baseline.previousRevision());
        equal(1, baseline.run());
        equal(1, baseline.revision());
        verifyReport(baseline, 25, 0);
        equal("410", noonResult(baseline));
        var identical = engine.evaluate("12:00:00", "at", DOCS);
        equal(List.of(), identical.changed());
        equal(1, identical.revision());
        equal(2, identical.run());
        verifyReport(identical, 0, 25);
        for (var suite : Engine.Suite.values()) {
            require(identical.evidence().get(suite) == baseline.evidence().get(suite), "reuse exact original evidence");
        }
        var shifted = engine.evaluate("12:05", "at", DOCS);
        equal(List.of("cutoff"), shifted.changed());
        equal("302", noonResult(shifted));
        verifyReport(shifted, 15, 10);
        lineage(shifted, Engine.Suite.REDIRECT, 3, 2);
        lineage(shifted, Engine.Suite.CREATION, 1, 1);
        lineage(shifted, Engine.Suite.INTEGRATION, 3, 2);
        var host = engine.evaluate("12:05", "at", SUPPORT);
        equal(List.of("host"), host.changed());
        verifyReport(host, 18, 7);
        lineage(host, Engine.Suite.REDIRECT, 3, 2);
        lineage(host, Engine.Suite.CREATION, 4, 3);
        lineage(host, Engine.Suite.INTEGRATION, 4, 3);
        var boundary = engine.evaluate("12:05", "after", SUPPORT);
        equal(List.of("boundary"), boundary.changed());
        verifyReport(boundary, 15, 10);
        lineage(boundary, Engine.Suite.CREATION, 4, 3);
        var restored = engine.evaluate("12:00", "at", DOCS);
        equal(4, restored.previousRevision());
        equal(5, restored.revision());
        equal(6, restored.run());
        verifyReport(restored, 25, 0);
        for (var suite : Engine.Suite.values()) lineage(restored, suite, 6, 5);
    }

    private static void validationIsAtomic() {
        var engine = new Engine();
        for (String time : List.of("", "24:00", "12:60", "01:00:60", "9:00", "09:00:00.5", "09:00Z")) {
            invalid(() -> engine.run(time, "at", DOCS));
        }
        invalid(() -> engine.run(null, "at", DOCS));
        invalid(() -> engine.run("12:00", null, DOCS));
        invalid(() -> engine.run("12:00", "late", DOCS));
        invalid(() -> engine.run("12:00", "after", null));
        invalid(() -> engine.run("12:00", "after", "docs.example.invalid"));
        var first = engine.evaluate("12:00", "at", DOCS);
        equal(1, first.run());
        invalid(() -> engine.run("24:00", "after", SUPPORT));
        var next = engine.evaluate("12:00", "at", DOCS);
        equal(2, next.run());
        equal(1, next.revision());
        verifyReport(next, 0, 25);
    }

    private static void midnightAndEndOfDay() {
        for (String time : List.of("00:00:00", "23:59:59")) {
            for (String boundary : List.of("at", "after")) {
                var result = new Engine().evaluate(time, boundary, SUPPORT);
                verifyReport(result, 25, 0);
                equal(time.startsWith("00") ? "410" : "302", noonResult(result));
            }
        }
    }

    private static void concurrentRuns() throws Exception {
        var engine = new Engine();
        try (var workers = Executors.newVirtualThreadPerTaskExecutor()) {
            var futures = new ArrayList<Future<Engine.Report>>();
            for (int i = 0; i < 12; i++) futures.add(workers.submit(() -> engine.evaluate("12:00", "at", DOCS)));
            var numbers = new HashSet<Integer>();
            int executed = 0;
            for (var future : futures) {
                var report = future.get();
                numbers.add(report.run());
                equal(1, report.revision());
                executed += (int) report.data().get("executedChecks");
            }
            equal(12, numbers.size());
            equal(25, executed);
        }
    }

    private static void reportEncodingAndFailures() {
        String payload = new Engine().run("12:00", "at", DOCS);
        require(payload.contains("\"executedChecks\":25"), "serialized count");
        require(payload.contains("\"status\":\"executed\""), "serialized disposition");
        equal("\"a\\\"b\\\\c\\u000a\"", Json.encode("a\"b\\c\n"));
        var failed = new Engine.Evidence(2, 1, List.of(new ReviewSuites.Check("Probe", "https://docs.example/", "302", "410")));
        equal(false, failed.passed());
        var report = new Engine.Report(2, 1, 1, Rules.parse("12:00", "at", DOCS), List.of(),
            Map.of(Engine.Suite.REDIRECT, failed, Engine.Suite.CREATION, failed, Engine.Suite.INTEGRATION, failed));
        equal(false, report.data().get("passed"));
    }

    private static String noonResult(Engine.Report report) {
        return report.evidence().get(Engine.Suite.INTEGRATION).checks().stream()
            .filter(check -> check.name().equals("Fixed request at 12:00:00 UTC")).findFirst().orElseThrow().actual();
    }

    private static void verifyReport(Engine.Report report, int executed, int reused) {
        var data = report.data();
        equal(true, data.get("passed"));
        equal(executed, data.get("executedChecks"));
        equal(reused, data.get("reusedChecks"));
        equal(executed + reused, data.get("totalChecks"));
    }

    private static void lineage(Engine.Report report, Engine.Suite suite, int run, int revision) {
        equal(run, report.evidence().get(suite).sourceRun());
        equal(revision, report.evidence().get(suite).sourceRevision());
    }

    private static void invalid(Runnable action) {
        try {
            action.run();
        } catch (IllegalArgumentException expected) {
            assertions++;
            return;
        }
        throw new AssertionError("Expected IllegalArgumentException");
    }

    private static void equal(Object expected, Object actual) {
        require(Objects.equals(expected, actual), "expected " + expected + ", got " + actual);
    }

    private static void require(boolean result, String message) {
        if (!result) throw new AssertionError(message);
        assertions++;
    }
}
