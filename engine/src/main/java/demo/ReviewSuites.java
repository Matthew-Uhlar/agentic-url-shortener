package demo;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.LocalTime;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/** Fixed suites that drive the same ReviewerLinks create and resolve path the live server uses. */
final class ReviewSuites {
    /** url is the destination or short path the check submits or resolves; empty for a store count. */
    record Check(String name, String url, String expected, String actual) {
        boolean passed() { return expected.equals(actual); }
    }

    private record Response(int status, String value) {}

    /** A clock each suite moves to its probe times; suites never share one. */
    private static final class ScenarioClock extends Clock {
        private Instant now = Rules.SCENARIO_DATE.atStartOfDay(ZoneOffset.UTC).minusHours(1).toInstant();
        @Override public ZoneId getZone() { return ZoneOffset.UTC; }
        @Override public Clock withZone(ZoneId zone) { return Clock.fixed(now, zone); }
        @Override public Instant instant() { return now; }
    }

    /** Links created under these rules expire at the rule cutoff on the scenario date. */
    private record Scenario(ScenarioClock clock, ReviewerLinks links, String host) {
        static Scenario of(Rules rules) {
            var clock = new ScenarioClock();
            var ttl = Duration.between(clock.now, rules.expiresAt());
            return new Scenario(clock, new ReviewerLinks(clock, ttl, 8, rules.boundary().equals("at")), rules.host());
        }

        Response create(String destination) {
            try {
                return new Response(201, links.create(destination, host).code());
            } catch (ReviewerLinks.Rejected rejected) {
                return new Response(422, "");
            }
        }

        Response resolve(String code, Instant at) {
            clock.now = at;
            var result = links.resolve(code);
            return new Response(result.status(), result.destination());
        }
    }

    private static final String STORED_URL = "https://docs.example/guide?a=1#start";

    static List<Check> redirect(Rules rules) {
        Instant cutoff = rules.expiresAt();
        var app = Scenario.of(rules);
        // The stored link predates the host rule, so it is created without a host policy.
        String code = app.links().create(STORED_URL).code();
        var before = app.resolve(code, cutoff.minusSeconds(1));
        var at = app.resolve(code, cutoff);
        var after = app.resolve(code, cutoff.plusSeconds(1));
        return List.of(
            status("Existing link one second before cutoff", STORED_URL, 302, before),
            new Check("Redirect preserves the stored destination", STORED_URL, STORED_URL, before.value()),
            status("Existing link exactly at cutoff (" + cutoff + ")", STORED_URL, expectedAtCutoff(rules), at),
            noonProbe(app, code, STORED_URL, rules),
            status("Existing link one second after cutoff", STORED_URL, 410, after),
            new Check("Expired link omits the redirect location", STORED_URL, "", after.value()),
            status("Unknown short code", "/s/missing0", 404, app.resolve("missing0", cutoff.minusSeconds(1)))
        );
    }

    static List<Check> creation(Rules rules) {
        var app = Scenario.of(rules);
        String host = rules.host();
        String other = otherHost(host);
        var checks = new ArrayList<Check>();
        checks.add(created(app, "Allowed HTTPS destination", "https://" + host + "/guide", 201));
        checks.add(created(app, "Host matching ignores case", "https://" + host.toUpperCase(Locale.ROOT), 201));
        checks.add(created(app, "Explicit default HTTPS port", "https://" + host + ":443/a", 201));
        checks.add(created(app, "Other destination host", "https://" + other + "/guide", 422));
        checks.add(created(app, "Host suffix lookalike", "https://" + host + ".invalid/guide", 422));
        checks.add(created(app, "Embedded credentials", "https://user@" + host + "/guide", 422));
        checks.add(created(app, "Unencrypted scheme", "http://" + host + "/guide", 422));
        checks.add(created(app, "Non-default port", "https://" + host + ":444/guide", 422));
        checks.add(created(app, "Relative URL", "/guide", 422));
        checks.add(new Check("Only accepted destinations were stored", "", "3", Integer.toString(app.links().size())));
        return List.copyOf(checks);
    }

    static List<Check> integration(Rules rules) {
        var app = Scenario.of(rules);
        String address = "https://" + rules.host() + "/guide?section=2#top";
        var created = app.create(address);
        Instant cutoff = rules.expiresAt();
        var before = app.resolve(created.value(), cutoff.minusSeconds(1));
        var at = app.resolve(created.value(), cutoff);
        var after = app.resolve(created.value(), cutoff.plusSeconds(1));
        String blocked = "https://" + otherHost(rules.host()) + "/blocked";
        var rejected = app.create(blocked);
        return List.of(
            status("Create a link under the active rules", address, 201, created),
            status("Resolve the returned code before expiry", address, 302, before),
            new Check("Returned code resolves to the submitted URL", address, address, before.value()),
            status("Resolve the returned code at the exact deadline", address, expectedAtCutoff(rules), at),
            status("Resolve the returned code after expiry", address, 410, after),
            noonProbe(app, created.value(), address, rules),
            status("Create refuses the other host", blocked, 422, rejected),
            new Check("Rejected creation leaves storage unchanged", "", "1", Integer.toString(app.links().size()))
        );
    }

    private static Check noonProbe(Scenario app, String code, String url, Rules rules) {
        Instant noon = Rules.SCENARIO_DATE.atTime(LocalTime.NOON).toInstant(ZoneOffset.UTC);
        int expected = LocalTime.NOON.isBefore(rules.cutoff()) ? 302
            : LocalTime.NOON.isAfter(rules.cutoff()) ? 410 : expectedAtCutoff(rules);
        return status("Fixed request at 12:00:00 UTC", url, expected, app.resolve(code, noon));
    }

    private static int expectedAtCutoff(Rules rules) {
        return switch (rules.boundary()) {
            case "at" -> 410;
            case "after" -> 302;
            default -> throw new IllegalStateException("Unknown boundary");
        };
    }

    private static String otherHost(String host) {
        return host.equals("docs.example") ? "support.example" : "docs.example";
    }

    private static Check created(Scenario app, String name, String destination, int expected) {
        return status(name, destination, expected, app.create(destination));
    }

    private static Check status(String name, String url, int expected, Response response) {
        return new Check(name, url, Integer.toString(expected), Integer.toString(response.status()));
    }
}
