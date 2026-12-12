import demo.Destinations;
import demo.Engine;
import demo.Json;
import demo.ReviewerLinks;
import demo.UrlStream;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

/** Private stdio adapter. No network listener, shell, file paths or model credentials. */
public final class WorkspaceProduct {
    private static final String UTF = "text/plain; charset=utf-8";
    private static final String JSON = "application/json; charset=utf-8";
    private final ReviewerLinks links = new ReviewerLinks();
    private final Map<String, Long> redirects = new HashMap<>();
    private final Map<String, Draft> drafts = new HashMap<>();
    private static final int MAX_ACCOUNTS = 12;
    private final UrlStream.LocalLinks local;
    private final String epoch = UUID.randomUUID().toString();

    private static final class Draft {
        final Engine engine = new Engine();
        final String id = UUID.randomUUID().toString();
        long sequence;
        String latest = "null";
        final List<String> history = new ArrayList<>();
    }

    WorkspaceProduct(String authority) {
        local = new UrlStream.LocalLinks(authority, links);
    }

    private Map<String, Object> response(int status, String type, String body, Map<String, String> headers) {
        return Map.of("status", status, "type", type, "body", body, "headers", headers);
    }

    private Map<String, Object> error(int status, String reason) {
        return response(status, JSON, Json.encode(Map.of("error", "Request refused.", "reason", reason)), Map.of());
    }

    private static Map<String, Object> details(ReviewerLinks.Details item) {
        return Map.of("code", item.code(), "clicks", item.clicks(), "maxClicks", item.maxClicks(),
                      "paused", item.paused(), "allowPause", item.allowPause());
    }

    private String etag(Draft d) {
        return "\"" + epoch + "-" + d.id + "-" + d.sequence + "\"";
    }

    private static void require(boolean value) {
        if (!value) throw new IllegalArgumentException("Invalid product request.");
    }

    private Draft draft(String actor) {
        require(actor.matches("[0-9a-f-]{36}"));
        require(drafts.containsKey(actor) || drafts.size() < MAX_ACCOUNTS);
        return drafts.computeIfAbsent(actor, key -> new Draft());
    }

    // The shortener never fetches destinations or resolves DNS.
    private static String destinationError(String destination, String approvedHost) {
        var inspected = Destinations.inspect(destination, approvedHost);
        if (!inspected.allowed()) return inspected.reason();
        var host = java.net.URI.create(destination).getHost().toLowerCase(java.util.Locale.ROOT);
        if (!host.contains(".") || host.endsWith(".localhost") || host.endsWith(".local")
                || host.endsWith(".internal") || host.endsWith(".home.arpa")) {
            return "Use a public DNS destination.";
        }
        return null;
    }

    private Map<String, Object> call(String[] a) {
        switch (a[0]) {
            case "create": {
                // The gateway appends the active policy for every request, including
                // anonymous creates. Existing links share this store across changes.
                require((a.length == 6 || a.length == 9) && (a[3].isEmpty() || ReviewerLinks.validCreator(a[3])));
                require(a[4].matches("[1-9][0-9]{0,3}") && a[5].matches("[1-9][0-9]{0,3}"));
                int minutes = Integer.parseInt(a[4]), capacity = Integer.parseInt(a[5]);
                require(minutes <= 1440 && capacity <= 2048);
                int maxClicks = 0;
                boolean allowPause = false;
                String preferredCode = "";
                if (a.length == 9) {
                    require(a[6].matches("0|[1-9][0-9]{0,5}") && Set.of("true", "false").contains(a[7]));
                    maxClicks = Integer.parseInt(a[6]);
                    allowPause = a[7].equals("true");
                    preferredCode = a[8];
                }
                String reason = destinationError(a[1], a[2]);
                if (reason != null) return error(422, reason);
                if (!a[3].isEmpty() && !redirects.containsKey(a[3]) && redirects.size() >= MAX_ACCOUNTS)
                    return error(503, "Account capacity reached.");
                var made = links.create(a[1], a[2], Duration.ofMinutes(minutes), capacity,
                                        a[3], maxClicks, allowPause, preferredCode);
                if (!a[3].isEmpty()) redirects.putIfAbsent(a[3], 0L);
                return response(201, UTF, made.destination(),
                        Map.of("Location", "/s/" + made.code(), "Link-Expires-At", made.expiresAt().toString()));
            }
            case "resolve": {
                require(a.length == 3 && a[1].matches("[a-zA-Z0-9]{8}") && Set.of("GET","HEAD").contains(a[2]));
                ReviewerLinks.Resolution result;
                if (a[2].equals("GET")) {
                    var followed = links.follow(a[1]);
                    result = followed.redirect();
                    if (!followed.creator().isEmpty()) redirects.merge(followed.creator(), 1L, Long::sum);
                } else result = links.resolve(a[1]);
                return response(result.status(), UTF, "",
                        result.status() == 302 ? Map.of("Location", result.destination()) : Map.of());
            }
            case "manage": {
                require(a.length == 4 && Set.of("pause", "resume").contains(a[3]));
                var item = links.manage(a[1], a[2], a[3].equals("pause"));
                if (item == null) return error(404, "Link unavailable.");
                return response(200, JSON, Json.encode(details(item)), Map.of());
            }
            case "mine": {
                require(a.length == 2);
                if (!ReviewerLinks.validCreator(a[1])) return error(404, "Links unavailable.");
                var items = links.mine(a[1]).stream().map(WorkspaceProduct::details).toList();
                return response(200, JSON, Json.encode(Map.of("links", items)), Map.of());
            }
            case "reset-features": {
                require(a.length == 1);
                links.resetFeatures();
                return response(200, JSON, Json.encode(Map.of("reset", true)), Map.of());
            }
            case "stats": {
                require(a.length == 2 && a[1].matches("[0-9a-f-]{36}"));
                return response(200, JSON, Json.encode(Map.of("redirects", redirects.getOrDefault(a[1], 0L))), Map.of());
            }
            case "history": {
                require(a.length == 2);
                return response(200, JSON, "[" + String.join(",", draft(a[1]).history) + "]", Map.of());
            }
            case "state": {
                require(a.length == 2);
                var d = draft(a[1]);
                return response(200, JSON, d.latest, Map.of("ETag", etag(d)));
            }
            case "run": {
                require(a.length == 6);
                var d = draft(a[1]);
                if (!etag(d).equals(a[2])) return error(412, "The current run has changed.");
                d.latest = d.engine.run(a[3], a[4], a[5]);
                d.history.add(0, d.latest);
                if (d.history.size() > 6) d.history.remove(6);
                d.sequence++;
                return response(200, JSON, d.latest, Map.of("ETag", etag(d)));
            }
            case "check": {
                require(a.length == 4 && a[1].matches("[a-zA-Z0-9]{8}"));
                require(a[2].length() <= Destinations.MAX_URL_LENGTH && Set.of("", "docs.example", "support.example").contains(a[3]));
                var tested = UrlStream.test(a[2], a[3].isEmpty() ? null : a[3], local);
                var decision = tested.decision();
                var redirect = links.resolve(a[1]);
                String target = tested.local() ? tested.redirect().destination() : a[2];
                boolean matches = redirect.status() == 302 && (redirect.destination().equals(target)
                    || (Destinations.inspect(target, null).allowed() && redirect.destination().equals(Destinations.canonical(target))));
                return response(200, JSON, Json.encode(Map.of("code", a[1], "destination", a[2], "verdict", decision.verdict(),
                    "reason", decision.reason(), "status", redirect.status(), "actualDestination", redirect.destination(),
                    "redirectMatches", matches)), Map.of());
            }
            case "stream": {
                require(a.length >= 5 && Set.of("", "docs.example", "support.example").contains(a[1]));
                int n = Integer.parseInt(a[2]), g = Integer.parseInt(a[3]), c = Integer.parseInt(a[4]);
                require(n >= 0 && n <= UrlStream.MAX_ROWS && (g == 0 || g == n) && c >= 0 && c <= UrlStream.MAX_SESSION_LINKS && a.length == 5+n+g+c);
                var inputs = new ArrayList<String>();
                var expected = new ArrayList<String>();
                var codes = new ArrayList<String>();
                for (int i=0; i<n; i++) { require(a[5+i].length() <= 8192); inputs.add(a[5+i]); }
                for (int i=0; i<g; i++) expected.add(a[5+n+i]);
                for (int i=0; i<c; i++) codes.add(a[5+n+g+i]);
                return response(200, JSON, UrlStream.evaluate(inputs, a[1], g == 0 ? null : expected, local, codes), Map.of());
            }
            default: return error(400, "Unknown product operation.");
        }
    }

    public static void main(String[] args) throws Exception {
        require(args.length == 1 && (args[0].matches("127\\.0\\.0\\.1:[0-9]{1,5}")
                || args[0].equals("short.example.org")));
        var worker = new WorkspaceProduct(args[0]);
        try (var reader = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8))) {
            String line;
            while ((line = reader.readLine()) != null) {
                Map<String,Object> out;
                try {
                    String[] fields = line.split("\\t", -1);
                    require(fields.length <= 1120);
                    for (int i=1; i<fields.length; i++) fields[i] = new String(Base64.getDecoder().decode(fields[i]), StandardCharsets.UTF_8);
                    out = worker.call(fields);
                } catch (ReviewerLinks.CodeTaken collision) {
                    out = worker.error(409, collision.getMessage());
                } catch (ReviewerLinks.Rejected rejected) {
                    out = worker.error(422, rejected.decision().reason());
                } catch (IllegalStateException full) {
                    out = worker.error(503, "Local product capacity reached.");
                } catch (IllegalArgumentException invalid) {
                    out = worker.error(400, "Invalid product request.");
                }
                System.out.println(Json.encode(out));
                System.out.flush();
            }
        }
    }
}
