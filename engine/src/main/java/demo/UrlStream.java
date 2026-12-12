package demo;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

/** Runs an ordered set of inputs through the shortener's destination validator. */
public final class UrlStream {
    private static final Set<String> VERDICTS = Set.of("allowed", "invalid", "disallowed");
    private static final Pattern CODE = Pattern.compile("[0-9A-Za-z]{8}");
    public static final int MAX_ROWS = 32;
    public static final int MAX_SESSION_LINKS = 1024;

    /**
     * This running server's own short links. Only the exact form http://AUTHORITY/s/CODE is recognised:
     * lower-case http, this server's 127.0.0.1:PORT, an 8-character code and no query or fragment.
     */
    public record LocalLinks(String authority, ReviewerLinks links) {
        public String shortUrl(String code) {
            return "http://" + authority + "/s/" + code;
        }

        /** The code of a local short link, or null for any other input. */
        public String code(String input) {
            String prefix = shortUrl("");
            if (input == null || !input.startsWith(prefix)) return null;
            String code = input.substring(prefix.length());
            return CODE.matcher(code).matches() ? code : null;
        }
    }

    /** A verdict, plus the live redirect when the input was a local short link (otherwise null). */
    public record Tested(Destinations.Decision decision, ReviewerLinks.Resolution redirect) {
        public boolean local() {
            return redirect != null;
        }
    }

    private UrlStream() {}

    /**
     * A local short link is resolved to its stored destination, which then gets the normal https
     * verdict. Every other input, including a foreign or malformed http link, goes straight to
     * {@link Destinations#inspect} and keeps its specific reason.
     */
    public static Tested test(String input, String allowedHost, LocalLinks local) {
        String code = local == null ? null : local.code(input);
        if (code == null) return new Tested(Destinations.inspect(input, allowedHost), null);
        var redirect = local.links().resolve(code);
        var decision = switch (redirect.status()) {
            case 302 -> {
                var inner = Destinations.inspect(redirect.destination(), allowedHost);
                yield new Destinations.Decision(inner.verdict(), inner.reasonCode(),
                    "Local short link → " + redirect.destination() + ". " + inner.reason());
            }
            case 410 -> local.links().clickLimitReached(code)
                ? new Destinations.Decision("invalid", "short_link_depleted",
                    "This local short link has reached its click limit (410).")
                : new Destinations.Decision("invalid", "short_link_expired",
                    "This local short link has expired (410), so it no longer points to a destination.");
            case 423 -> new Destinations.Decision("invalid", "short_link_paused",
                "The creator paused this local short link (423).");
            case 404 -> new Destinations.Decision("invalid", "short_link_missing",
                "This server has no short link with this code (404).");
            default -> new Destinations.Decision("invalid", "stored_destination",
                "The stored destination failed validation and was not sent.");
        };
        return new Tested(decision, redirect);
    }

    public static String evaluate(List<String> inputs, String allowedHost) {
        return evaluate(inputs, allowedHost, null);
    }

    /** An empty expected verdict leaves that row ungraded. */
    public static String evaluate(List<String> inputs, String allowedHost, List<String> expectedVerdicts) {
        return evaluate(inputs, allowedHost, expectedVerdicts, null, List.of());
    }

    /**
     * Session links are this server's codes, added automatically by the reviewer page. They are
     * reported under "links", count toward the verdict totals but not toward the 32 manual rows.
     */
    public static String evaluate(List<String> inputs, String allowedHost, List<String> expectedVerdicts,
                                  LocalLinks local, List<String> sessionCodes) {
        if (inputs == null || sessionCodes == null || inputs.size() > MAX_ROWS || sessionCodes.size() > MAX_SESSION_LINKS
                || inputs.isEmpty() && sessionCodes.isEmpty()) {
            throw new IllegalArgumentException("Include between 1 and 32 URL inputs.");
        }
        if (!sessionCodes.isEmpty() && local == null) throw new IllegalArgumentException("Session links need this server.");
        String host = "".equals(allowedHost) ? null : allowedHost;
        if (host != null && !Destinations.isDnsName(host)) {
            throw new IllegalArgumentException("Enter one DNS hostname for the host rule or leave it blank.");
        }
        if (expectedVerdicts != null && expectedVerdicts.size() != inputs.size()) {
            throw new IllegalArgumentException("Each input needs a corresponding expected verdict or an empty value.");
        }

        var counts = new LinkedHashMap<String, Integer>();
        for (String verdict : List.of("allowed", "invalid", "disallowed")) counts.put(verdict, 0);
        var rows = new ArrayList<Map<String, Object>>();
        int graded = 0;
        int matched = 0;
        for (int index = 0; index < inputs.size(); index++) {
            String input = inputs.get(index);
            if (input == null) throw new IllegalArgumentException("Each URL input must be a string.");
            var tested = test(input, host, local);
            var row = row(input, tested);
            counts.merge(tested.decision().verdict(), 1, Integer::sum);
            if (expectedVerdicts != null) {
                String expected = expectedVerdicts.get(index);
                if (expected == null || (!expected.isEmpty() && !VERDICTS.contains(expected))) {
                    throw new IllegalArgumentException("Expected verdicts must be allowed, invalid, disallowed or blank.");
                }
                if (!expected.isEmpty()) {
                    boolean matches = expected.equals(tested.decision().verdict());
                    graded++;
                    if (matches) matched++;
                    row.put("expected", expected);
                    row.put("matched", matches);
                }
            }
            rows.add(row);
        }
        var links = new ArrayList<Map<String, Object>>();
        for (String code : sessionCodes) {
            if (code == null || !CODE.matcher(code).matches()) throw new IllegalArgumentException("A short code is 8 letters or digits.");
            String input = local.shortUrl(code);
            var tested = test(input, host, local);
            counts.merge(tested.decision().verdict(), 1, Integer::sum);
            links.add(row(input, tested));
        }
        var report = new LinkedHashMap<String, Object>(counts);
        report.put("total", rows.size() + links.size());
        report.put("results", rows);
        if (!links.isEmpty()) report.put("links", links);
        report.put("graded", graded);
        report.put("matched", matched);
        return Json.encode(report);
    }

    private static Map<String, Object> row(String input, Tested tested) {
        var row = new LinkedHashMap<String, Object>();
        row.put("input", input);
        row.put("verdict", tested.decision().verdict());
        row.put("reasonCode", tested.decision().reasonCode());
        row.put("reason", tested.decision().reason());
        if (tested.local()) {
            row.put("redirectStatus", tested.redirect().status());
            row.put("destination", tested.redirect().destination());
        }
        return row;
    }
}
