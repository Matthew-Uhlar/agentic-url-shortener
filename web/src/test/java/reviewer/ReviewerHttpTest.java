package reviewer;

import demo.ReviewerLinks;
import java.io.IOException;
import java.io.InputStream;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.net.URI;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Set;

public final class ReviewerHttpTest {
    private static final String FORM = "application/x-www-form-urlencoded;charset=UTF-8";
    private static final String BASE = "cutoff=12%3A00%3A00&boundary=at&host=docs.example";
    private final HttpClient client = HttpClient.newBuilder().followRedirects(HttpClient.Redirect.NEVER).connectTimeout(Duration.ofSeconds(3)).build();
    private final String origin;

    private ReviewerHttpTest(int port) {
        origin = "http://127.0.0.1:" + port;
    }

    public static void main(String[] args) throws Exception {
        // Shorter than the server's 10-second default so the test can watch a stalled request end.
        // It must be set before the first HttpServer is created; ReviewerServer keeps it.
        System.setProperty("sun.net.httpserver.maxReqTime", "2");
        runtimeFloor();
        bindSetting();
        var clock = new ReviewClock();
        var links = new ReviewerLinks(clock, Duration.ofHours(1), 2);
        var server = ReviewerServer.start(0, links);
        try {
            require(server.getAddress().getAddress().isLoopbackAddress(), "loopback listener");
            var test = new ReviewerHttpTest(server.getAddress().getPort());
            test.stalledBody();
            test.verify();
            test.customLinks(clock);
            test.urlStream();
        } finally {
            server.stop(0);
        }
        var wireLinks = new ReviewerLinks(clock, Duration.ofHours(1), 64);
        var wire = ReviewerServer.start(0, wireLinks);
        try {
            var test = new ReviewerHttpTest(wire.getAddress().getPort());
            test.canonicalDestinations();
            test.locationOnTheWire(wireLinks);
            test.localShortLinks();
        } finally {
            wire.stop(0);
        }
        System.out.println("PASS: Java runtime floor, bind setting, canonical destinations, Location header bytes, local short links, stalled-request isolation, local assets, form submission, suite evidence, rejected requests, concurrent edits, custom URL creation, redirect headers, capacity, expiry and ordered test-stream verdicts.");
    }

    private void verify() throws Exception {
        var home = send(request("/").GET().build(), 200);
        require(home.body().contains("Try a rule change"), "reviewer page");
        for (String id : java.util.List.of("view-rules", "view-links", "view-all", "check-search", "check-filter")) {
            require(home.body().contains("id=\"" + id + "\""), "reviewer navigation and filters: " + id);
        }
        require(header(home, "Content-Security-Policy").contains("frame-ancestors 'none'"), "framing disabled");
        require(header(home, "Cache-Control").equals("no-store"), "fresh evidence");
        require(header(send(request("/app.js").GET().build(), 200), "Content-Type").startsWith("text/javascript"), "script");
        require(header(send(request("/style.css").GET().build(), 200), "Content-Type").startsWith("text/css"), "styles");
        require(header(send(request("/url-list.js").GET().build(), 200), "Content-Type").startsWith("text/javascript"), "URL list script");
        require(header(send(request("/scroll-cue.js").GET().build(), 200), "Content-Type").startsWith("text/javascript"), "scroll cue script");
        send(request("/session-links.js").GET().build(), 404);
        send(request("/").header("Host", "other.example").GET().build(), 403);
        send(request("/unknown").GET().build(), 404);
        send(request("/api/run").GET().build(), 405);

        var initial = state();
        String start = header(initial, "ETag");
        require(initial.body().equals("null"), "empty session");
        send(post(BASE, start, "http://other.example", FORM), 403);
        send(post(BASE, start, null, FORM), 403);
        send(post(BASE, start, origin, "text/plain"), 415);
        send(post("x".repeat(513), start, origin, FORM), 413);
        send(post(BASE + "&host=docs.example", start, origin, FORM), 400);
        send(post(BASE.replace("at&", "unknown&"), start, origin, FORM), 400);
        send(post(BASE.replace("%3A", "%zz"), start, origin, FORM), 400);
        send(post(BASE.replace("12%3A", "26%3A"), start, origin, FORM), 400);
        send(post(BASE, null, origin, FORM), 428);
        require(header(state(), "ETag").equals(start) && state().body().equals("null"), "rejections preserve state");

        var first = send(post(BASE, start, origin, FORM), 200);
        expectRun(first.body(), "\"run\":1,\"revision\":1,\"previousRevision\":0,\"changed\":[\"cutoff\",\"boundary\",\"host\"],"
                + "\"rules\":{\"cutoff\":\"12:00:00\",\"boundary\":\"at\",\"host\":\"docs.example\"}", 25, 0,
                suite("redirect", "Redirect resolution", "\"cutoff\",\"boundary\"", "executed", 1, 1, 7),
                suite("creation", "Link creation", "\"host\"", "executed", 1, 1, 10),
                suite("integration", "Create and resolve", "\"cutoff\",\"boundary\",\"host\"", "executed", 1, 1, 8),
                check("Existing link exactly at cutoff (2026-01-15T12:00:00Z)", "https://docs.example/guide?a=1#start", 410),
                check("Resolve the returned code at the exact deadline", "https://docs.example/guide?section=2#top", 410),
                check("Fixed request at 12:00:00 UTC", "https://docs.example/guide?a=1#start", 410),
                check("Fixed request at 12:00:00 UTC", "https://docs.example/guide?section=2#top", 410),
                check("Host matching ignores case", "https://DOCS.EXAMPLE", 201),
                check("Other destination host", "https://support.example/guide", 422),
                check("Unencrypted scheme", "http://docs.example/guide", 422),
                check("Unknown short code", "/s/missing0", 404),
                "{\"name\":\"Only accepted destinations were stored\",\"url\":\"\",\"expected\":\"3\",\"actual\":\"3\",\"passed\":true}");
        String tag1 = header(first, "ETag");
        require(!start.equals(tag1), "first update changes the tag");
        send(post(BASE, start, origin, FORM), 412);
        require(state().body().equals(first.body()), "stale update preserves latest evidence");

        String edit = BASE.replace("boundary=at", "boundary=after");
        var one = client.sendAsync(post(edit, tag1, origin, FORM), HttpResponse.BodyHandlers.ofString());
        var two = client.sendAsync(post(edit, tag1, origin, FORM), HttpResponse.BodyHandlers.ofString());
        var a = one.get();
        var b = two.get();
        require(Set.of(a.statusCode(), b.statusCode()).equals(Set.of(200, 412)), "one winning revision");
        var second = a.statusCode() == 200 ? a : b;
        expectRun(second.body(), "\"run\":2,\"revision\":2,\"previousRevision\":1,\"changed\":[\"boundary\"],"
                + "\"rules\":{\"cutoff\":\"12:00:00\",\"boundary\":\"after\",\"host\":\"docs.example\"}", 15, 10,
                suite("redirect", "Redirect resolution", "\"cutoff\",\"boundary\"", "executed", 2, 2, 7),
                suite("creation", "Link creation", "\"host\"", "reused", 1, 1, 10),
                suite("integration", "Create and resolve", "\"cutoff\",\"boundary\",\"host\"", "executed", 2, 2, 8),
                check("Existing link exactly at cutoff (2026-01-15T12:00:00Z)", "https://docs.example/guide?a=1#start", 302),
                check("Resolve the returned code at the exact deadline", "https://docs.example/guide?section=2#top", 302),
                check("Fixed request at 12:00:00 UTC", "https://docs.example/guide?a=1#start", 302),
                check("Existing link one second after cutoff", "https://docs.example/guide?a=1#start", 410));
        String host = edit.replace("docs.example", "support.example");
        var third = send(post(host, header(second, "ETag"), origin, FORM), 200);
        expectRun(third.body(), "\"run\":3,\"revision\":3,\"previousRevision\":2,\"changed\":[\"host\"],"
                + "\"rules\":{\"cutoff\":\"12:00:00\",\"boundary\":\"after\",\"host\":\"support.example\"}", 18, 7,
                suite("redirect", "Redirect resolution", "\"cutoff\",\"boundary\"", "reused", 2, 2, 7),
                suite("creation", "Link creation", "\"host\"", "executed", 3, 3, 10),
                suite("integration", "Create and resolve", "\"cutoff\",\"boundary\",\"host\"", "executed", 3, 3, 8),
                "{\"name\":\"Returned code resolves to the submitted URL\",\"url\":\"https://support.example/guide?section=2#top\","
                + "\"expected\":\"https://support.example/guide?section=2#top\","
                + "\"actual\":\"https://support.example/guide?section=2#top\",\"passed\":true}");
        var fourth = send(post(host, header(third, "ETag"), origin, FORM), 200);
        expectRun(fourth.body(), "\"run\":4,\"revision\":3,\"previousRevision\":3,\"changed\":[],"
                + "\"rules\":{\"cutoff\":\"12:00:00\",\"boundary\":\"after\",\"host\":\"support.example\"}", 0, 25,
                suite("redirect", "Redirect resolution", "\"cutoff\",\"boundary\"", "reused", 2, 2, 7),
                suite("creation", "Link creation", "\"host\"", "reused", 3, 3, 10),
                suite("integration", "Create and resolve", "\"cutoff\",\"boundary\",\"host\"", "reused", 3, 3, 8));
        require(state().body().equals(fourth.body()), "latest run survives a page reload");
    }

    private void customLinks(ReviewClock clock) throws Exception {
        var rules = state();
        String destination = "https://writer.example/archive/post?part=2&view=full#notes";
        var body = customForm(destination, "writer.example");
        send(request("/api/links").GET().build(), 405);
        send(request("/api/links").header("Content-Type", FORM)
                .POST(HttpRequest.BodyPublishers.ofString(body)).build(), 403);
        String tooLong = "The destination URL exceeds the 2,048-character limit.";
        rejected(customPost(body, "http://other.example", FORM), 403, "origin", "Submit this form from the local reviewer page.");
        rejected(customPost(body, origin, "text/plain"), 415, "content_type", "Use a URL-encoded form.");
        rejected(customPost(body + "&approvedHost=writer.example", origin, FORM), 400, "fields", "Supply each required field once.");
        rejected(customPost("x".repeat(80 * 1024), origin, FORM), 413, "length", tooLong);
        rejected(customPost(customForm("https://writer.example/" + "x".repeat(20_000), "writer.example"), origin, FORM),
                413, "length", tooLong);
        rejected(customPost(customForm(destination, "other.example"), origin, FORM), 422, "host_policy",
                "The URL is valid HTTPS but the rule allows only other.example.");
        rejected(customPost(customForm("https://docs.example/a", "doc\u017F.example"), origin, FORM), 422, "host_policy",
                "The approved host must be an ASCII DNS hostname.");
        String limit = "The URL exceeds the 2,048-character limit.";
        String[][] invalid = {
            {"http://writer.example/a", "scheme", "Use an absolute URL beginning with https://."},
            {"https://name@writer.example/a", "credentials", "Remove the username or password from the URL."},
            {"https://writer.example:444/a", "port", "Omit the port or specify the default HTTPS port 443."},
            {"https://writer.example:/a", "port", "Omit the port or specify the default HTTPS port 443."},
            {"https://127.0.0.1/a", "host", "Use an ASCII DNS hostname, including Punycode for international names."},
            {"https://writer.example/a\u202Eb", "format",
                "The URL contains an invisible formatting character, such as a bidirectional override."},
            {"https://writer.example/" + "x".repeat(2049 - 23), "length", limit}};
        require(invalid[6][0].length() == 2049, "one character over the limit");
        for (var row : invalid) {
            rejected(customPost(customForm(row[0], "writer.example"), origin, FORM), 422, row[1], row[2]);
        }
        var first = send(customPost(body, origin, FORM), 201);
        String path = header(first, "Location");
        require(path.matches("/s/[a-zA-Z0-9]{8}"), "short code shape");
        require(first.body().equals(destination), "created destination");
        String code = path.substring(3);
        var validCheck = send(recordCheck(code, destination, "", origin), 200);
        require(validCheck.body().contains("\"redirectMatches\":true") && validCheck.body().contains("\"verdict\":\"allowed\""),
                "session record matches live redirect");
        require(send(recordCheck(code, destination, "docs.example", origin), 200).body().contains("\"verdict\":\"disallowed\""),
                "record can redirect and violate the draft host policy");
        var wrong = send(recordCheck(code, "https://writer.example/changed", "", origin), 200);
        require(wrong.body().contains("\"redirectMatches\":false") && wrong.body().contains("\"status\":302"),
                "destination mismatch detected");
        require(send(recordCheck("unknown0", destination, "", origin), 200).body().contains("\"status\":404"),
                "unknown record detected");
        send(recordCheck(code, destination, "", "http://elsewhere.example"), 403);
        rejected(recordCheck("bad", destination, "", origin), 400, "code", "A short code is 8 letters or digits.", "The link was not checked.");
        rejected(recordCheck(code, "https://writer.example/" + "x".repeat(2048), "", origin), 400, "length",
                "The destination URL exceeds the 2,048-character limit.", "The link was not checked.");
        rejected(recordCheck(code, destination, "writer.example", origin), 400, "host_policy",
                "Choose no host policy, docs.example or support.example.", "The link was not checked.");
        require(header(first, "Link-Expires-At").equals(clock.instant().plus(Duration.ofHours(1)).toString()), "expiry time");
        var redirect = send(request(path).GET().build(), 302);
        require(header(redirect, "Location").equals(destination), "302 preserves path, query and fragment");
        require(redirect.body().isEmpty(), "302 has an empty response body");
        require(header(send(request(path).method("HEAD", HttpRequest.BodyPublishers.noBody()).build(), 302),
                "Location").equals(destination), "HEAD displays the redirect without following it");
        send(request(path).POST(HttpRequest.BodyPublishers.noBody()).build(), 405);
        send(request("/s/unknown0").GET().build(), 404);
        var second = send(customPost(body, origin, FORM), 201);
        require(!header(second, "Location").equals(path), "distinct short links");
        rejected(customPost(body, origin, FORM), 503, "capacity",
                "This session has reached its link limit. Try again after a link expires.");
        clock.now = clock.now.plus(Duration.ofHours(1));
        var expired = send(request(path).GET().build(), 410);
        require(send(recordCheck(code, destination, "", origin), 200).body().contains("\"status\":410"),
                "expired record detected");
        require(expired.headers().firstValue("Location").isEmpty(), "expired code cannot redirect");
        send(customPost(body, origin, FORM), 201);
        send(request(path).GET().build(), 404);
        require(header(state(), "ETag").equals(header(rules, "ETag")) && state().body().equals(rules.body()),
                "custom links preserve rule verification evidence");
    }

    private static void bindSetting() throws Exception {
        require(ReviewerServer.listenAddress(null, 8765).getAddress().isLoopbackAddress(), "loopback listener by default");
        require(ReviewerServer.listenAddress("", 8765).getAddress().isLoopbackAddress(), "empty bind setting means loopback");
        var wildcard = ReviewerServer.listenAddress("0.0.0.0", 8765);
        require(wildcard.getAddress().isAnyLocalAddress() && wildcard.getPort() == 8765, "container bind setting");
        for (String refused : List.of("localhost", "192.168.1.10", "::", " 0.0.0.0")) {
            try {
                ReviewerServer.listenAddress(refused, 8765);
                throw new AssertionError("accepted bind address " + refused);
            } catch (IllegalArgumentException expected) {
                // Only the two documented values are accepted.
            }
        }
    }

    private static void runtimeFloor() {
        for (String old : List.of("21", "21.0.1", "21.0.9", "21.0.9.1+3-LTS", "17.0.14")) {
            require(!ReviewerServer.supportedRuntime(Runtime.Version.parse(old)), "refuses Java " + old);
        }
        for (String current : List.of("21.0.10", "21.0.10+7-LTS", "21.0.13.1", "22", "25.0.1", "27", "27.0.1")) {
            require(ReviewerServer.supportedRuntime(Runtime.Version.parse(current)), "accepts Java " + current);
        }
    }

    /** Creation stores the canonical form; stream, check and create agree on the same input. */
    private void canonicalDestinations() throws Exception {
        String typed = "HTTPS://Writer.Example:443/a/b?q=1#Top";
        String canonical = "https://writer.example/a/b?q=1#Top";
        var created = send(customPost(customForm(typed, "writer.example"), origin, FORM), 201);
        require(created.body().equals(canonical), "created body is the canonical destination: " + created.body());
        String code = header(created, "Location").substring(3);
        require(header(send(request("/s/" + code).GET().build(), 302), "Location").equals(canonical), "redirect to canonical");
        for (String input : List.of(typed, canonical)) {
            var check = send(recordCheck(code, input, "", origin), 200).body();
            require(check.contains("\"verdict\":\"allowed\"") && check.contains("\"redirectMatches\":true"),
                    "check matches the canonical redirect for " + input + ": " + check);
        }
        String dots = "https://writer.example/a/%2E%2e/b";
        String reason = "Remove '.' and '..' path segments, including the encoded forms %2e and %2E.";
        rejected(customPost(customForm(dots, "writer.example"), origin, FORM), 422, "dot_segment", reason);
        var dotCheck = send(recordCheck(code, dots, "", origin), 200).body();
        require(dotCheck.contains("\"verdict\":\"invalid\"") && dotCheck.contains("\"reason\":\"" + reason + "\"")
                && dotCheck.contains("\"redirectMatches\":false"), "check reports the dot segment: " + dotCheck);
        var stream = send(streamPost("host=&url=" + URLEncoder.encode(typed, StandardCharsets.UTF_8)
                + "&url=" + URLEncoder.encode(dots, StandardCharsets.UTF_8), origin), 200).body();
        require(stream.equals("{\"allowed\":1,\"invalid\":1,\"disallowed\":0,\"total\":2,\"results\":["
                + "{\"input\":\"" + typed + "\",\"verdict\":\"allowed\",\"reasonCode\":\"allowed\","
                + "\"reason\":\"The URL satisfies the HTTPS destination rules.\"},"
                + "{\"input\":\"" + dots + "\",\"verdict\":\"invalid\",\"reasonCode\":\"dot_segment\",\"reason\":\"" + reason + "\"}],"
                + "\"graded\":0,\"matched\":0}"), "stream verdicts: " + stream);
    }

    /** This server's own http short link is tested by its https destination; near misses keep the scheme reason. */
    private void localShortLinks() throws Exception {
        var created = send(customPost(customForm("https://writer.example/a?b=1", "writer.example"), origin, FORM), 201);
        String code = header(created, "Location").substring(3);
        String own = origin + "/s/" + code;
        int port = URI.create(origin).getPort();
        String otherPort = "http://127.0.0.1:" + (port == 65535 ? port - 1 : port + 1) + "/s/" + code;
        String scheme = "\"verdict\":\"invalid\",\"reasonCode\":\"scheme\",\"reason\":\"Use an absolute URL beginning with https://.\"}";
        var stream = send(streamPost("host=docs.example&url=" + URLEncoder.encode(own, StandardCharsets.UTF_8) + "&expected=disallowed"
                + "&url=" + URLEncoder.encode(otherPort, StandardCharsets.UTF_8) + "&expected="
                + "&url=http%3A%2F%2Fwriter.example%2Fa&expected="
                + "&url=" + URLEncoder.encode(own + "?x=1", StandardCharsets.UTF_8) + "&expected="
                + "&link=" + code + "&link=absent00", origin), 200).body();
        String outside = "\"verdict\":\"disallowed\",\"reasonCode\":\"host_policy\",\"reason\":\"Local short link \u2192 "
                + "https://writer.example/a?b=1. The URL is valid HTTPS but the rule allows only docs.example.\","
                + "\"redirectStatus\":302,\"destination\":\"https://writer.example/a?b=1\"";
        require(stream.equals("{\"allowed\":0,\"invalid\":4,\"disallowed\":2,\"total\":6,\"results\":["
                + "{\"input\":\"" + own + "\"," + outside + ",\"expected\":\"disallowed\",\"matched\":true},"
                + "{\"input\":\"" + otherPort + "\"," + scheme + ","
                + "{\"input\":\"http://writer.example/a\"," + scheme + ","
                + "{\"input\":\"" + own + "?x=1\"," + scheme + "],"
                + "\"links\":[{\"input\":\"" + own + "\"," + outside + "},"
                + "{\"input\":\"" + origin + "/s/absent00\",\"verdict\":\"invalid\",\"reasonCode\":\"short_link_missing\","
                + "\"reason\":\"This server has no short link with this code (404).\",\"redirectStatus\":404,\"destination\":\"\"}],"
                + "\"graded\":1,\"matched\":1}"), "local short links in the stream: " + stream);
        require(send(streamPost("host=&link=" + code, origin), 200).body().equals("{\"allowed\":1,\"invalid\":0,\"disallowed\":0,"
                + "\"total\":1,\"results\":[],\"links\":[{\"input\":\"" + own + "\",\"verdict\":\"allowed\",\"reasonCode\":\"allowed\","
                + "\"reason\":\"Local short link \u2192 https://writer.example/a?b=1. The URL satisfies the HTTPS destination rules.\","
                + "\"redirectStatus\":302,\"destination\":\"https://writer.example/a?b=1\"}],\"graded\":0,\"matched\":0}"),
                "a session link alone");
        send(streamPost("host=&link=short", origin), 400);
        send(streamPost("host=&url=a" + ("&link=" + code).repeat(1025), origin), 400);
        send(streamPost("host=" + "&url=".repeat(32) + ("&link=" + code).repeat(40), origin), 200);
        var check = send(recordCheck(code, own, "", origin), 200).body();
        require(check.contains("\"verdict\":\"allowed\"") && check.contains("\"redirectMatches\":true")
                && check.contains("\"reason\":\"Local short link \u2192 https://writer.example/a?b=1. The URL satisfies the HTTPS destination rules.\""),
                "check-link resolves a local short link: " + check);
        require(send(recordCheck(code, otherPort, "", origin), 200).body().contains("\"reason\":\"Use an absolute URL beginning with https://.\""),
                "check-link keeps the scheme reason for another port");
        rejected(customPost(customForm(own, "127.0.0.1"), origin, FORM), 422, "scheme", "Use an absolute URL beginning with https://.");
        rejected(customPost(customForm(own.replace("http:", "https:"), "writer.example"), origin, FORM), 422, "host",
                "Use an ASCII DNS hostname, including Punycode for international names.");
    }

    /** CR, LF and non-ASCII bytes never reach a Location header, whether submitted or planted in the store. */
    private void locationOnTheWire(ReviewerLinks store) throws Exception {
        String[] hostile = {
            "https://writer.example/a%0d%0aSet-Cookie:%20x=1", "https://writer.example/a%0D%0A%20folded",
            "https://writer.example/a\r\nSet-Cookie: x=1", "https://writer.example/a\r\n folded", "https://writer.example/a\nb",
            "https://writer.example/a\rb", "https://writer.example/a\u0085b", "https://writer.example/a\u2028b",
            "https://writer.example/caf\u00e9\r\nX: y"};
        for (String value : hostile) {
            String form = customForm(value, "writer.example");
            String response = raw("POST /api/links HTTP/1.1\r\nHost: " + authority() + "\r\nOrigin: " + origin
                    + "\r\nContent-Type: application/x-www-form-urlencoded\r\nContent-Length: " + form.length()
                    + "\r\nConnection: close\r\n\r\n" + form);
            require(response.startsWith("HTTP/1.1 422 "), "creation refuses " + value.replace("\r", "\\r").replace("\n", "\\n"));
            cleanHead(response);
        }
        String unicode = "https://writer.example/caf\u00e9?q=\u00fc#\u00df";
        String form = customForm(unicode, "writer.example");
        String created = raw("POST /api/links HTTP/1.1\r\nHost: " + authority() + "\r\nOrigin: " + origin
                + "\r\nContent-Type: application/x-www-form-urlencoded\r\nContent-Length: " + form.length()
                + "\r\nConnection: close\r\n\r\n" + form);
        require(created.startsWith("HTTP/1.1 201 "), "Unicode destination accepted");
        String path = location(cleanHead(created));
        String redirect = raw("GET " + path + " HTTP/1.1\r\nHost: " + authority() + "\r\nConnection: close\r\n\r\n");
        require(redirect.startsWith("HTTP/1.1 302 "), "Unicode link redirects");
        require(location(cleanHead(redirect)).equals("https://writer.example/caf%C3%A9?q=%C3%BC#%C3%9F"), "percent-encoded Location");

        String[] planted = {"https://writer.example/a\r\nSet-Cookie: x=1", "https://writer.example/a\r\n folded",
            "https://writer.example/a\nb", "https://writer.example/caf\u00e9", "https://writer.example/\u00e9\r\nX: y",
            "https://writer.example/a%0d%0aX: y", "HTTPS://WRITER.example:443/a", "https://writer.example/a/../b"};
        for (String value : planted) {
            String code = store.injectUncheckedForTest(value).code();
            for (String method : List.of("GET", "HEAD")) {
                String response = raw(method + " /s/" + code + " HTTP/1.1\r\nHost: " + authority() + "\r\nConnection: close\r\n\r\n");
                require(response.startsWith("HTTP/1.1 500 "), method + " of a planted value answers 500");
                require(location(cleanHead(response)) == null, "no Location for a planted value");
                if (method.equals("GET")) {
                    require(response.endsWith("\r\n\r\nThe stored destination failed validation and was not sent."), "fixed 500 message");
                }
            }
        }
    }

    private String authority() {
        return origin.substring("http://".length());
    }

    /** Sends one request over a raw socket and returns the response as ISO-8859-1, one char per byte. */
    private String raw(String request) throws IOException {
        int port = URI.create(origin).getPort();
        try (var socket = new Socket("127.0.0.1", port)) {
            socket.setSoTimeout(5000);
            socket.getOutputStream().write(request.getBytes(StandardCharsets.UTF_8));
            socket.getOutputStream().flush();
            return new String(socket.getInputStream().readAllBytes(), StandardCharsets.ISO_8859_1);
        }
    }

    /** The status line and headers: printable ASCII only, with CR only as part of each CRLF. */
    private static List<String> cleanHead(String response) {
        int end = response.indexOf("\r\n\r\n");
        require(end > 0, "response has a header block");
        var lines = List.of(response.substring(0, end).split("\r\n", -1));
        for (String line : lines) {
            require(line.chars().allMatch(c -> c >= 0x20 && c < 0x7f), "header line holds only printable ASCII: " + line);
            require(!line.startsWith(" ") && !line.startsWith("\t"), "no folded header line");
        }
        return lines;
    }

    private static String location(List<String> head) {
        String found = null;
        for (String line : head) {
            if (line.regionMatches(true, 0, "Location:", 0, 9)) {
                require(found == null, "one Location header");
                found = line.substring(9).strip();
            }
        }
        return found;
    }

    private void rejected(HttpRequest request, int status, String code, String reason) throws Exception {
        rejected(request, status, code, reason, "The short link was not created.");
    }

    private void rejected(HttpRequest request, int status, String code, String reason, String error) throws Exception {
        var response = send(request, status);
        require(header(response, "Content-Type").equals("application/json; charset=utf-8"), "JSON rejection " + code);
        String expected = "{\"error\":\"" + error + "\",\"reasonCode\":\"" + code + "\",\"reason\":\"" + reason + "\"}";
        require(response.body().equals(expected), "rejection reason: expected " + expected + ", got " + response.body());
    }

    /** A request whose body never arrives must not delay other requests, and the server must end it. */
    private void stalledBody() throws Exception {
        int port = URI.create(origin).getPort();
        try (var stalled = new Socket("127.0.0.1", port)) {
            stalled.getOutputStream().write(("POST /api/links HTTP/1.1\r\nHost: 127.0.0.1:" + port + "\r\nOrigin: " + origin
                    + "\r\nContent-Type: application/x-www-form-urlencoded\r\nContent-Length: 100\r\n\r\ndestination=")
                    .getBytes(StandardCharsets.US_ASCII));
            stalled.getOutputStream().flush();
            Thread.sleep(200);
            long start = System.nanoTime();
            var quick = client.send(request("/api/state").timeout(Duration.ofSeconds(1)).GET().build(),
                    HttpResponse.BodyHandlers.ofString());
            long elapsed = Duration.ofNanos(System.nanoTime() - start).toMillis();
            require(quick.statusCode() == 200 && quick.body().equals("null"), "state answers beside a stalled request");
            require(elapsed < 1000, "state answered in " + elapsed + " ms beside a stalled request");
            // maxReqTime is 2 s here; the server's timer closes the connection soon after.
            stalled.setSoTimeout(8000);
            long wait = System.nanoTime();
            try (InputStream in = stalled.getInputStream()) {
                in.readAllBytes();
            } catch (SocketTimeoutException hung) {
                throw new AssertionError("The stalled request was never ended by the server.");
            } catch (IOException reset) {
                // A reset also ends the stalled request.
            }
            require(Duration.ofNanos(System.nanoTime() - wait).toSeconds() < 6, "stalled request ended by the request time limit");
        }
    }

    private static void expectRun(String body, String head, int executed, int reused, String... parts) {
        require(body.startsWith("{" + head + ",\"passed\":true,\"suites\":["), "run header: " + body);
        require(body.endsWith("],\"totalChecks\":25,\"executedChecks\":" + executed + ",\"reusedChecks\":" + reused + "}"),
                "run totals: " + body);
        for (String part : parts) require(body.contains(part), "run evidence contains " + part);
    }

    private static String suite(String id, String label, String inputs, String status, int run, int revision, int count) {
        return "{\"id\":\"" + id + "\",\"label\":\"" + label + "\",\"inputs\":[" + inputs + "],\"status\":\"" + status
                + "\",\"sourceRun\":" + run + ",\"sourceRevision\":" + revision + ",\"passed\":true,\"checkCount\":" + count
                + ",\"checks\":[";
    }

    private static String check(String name, String url, int status) {
        return "{\"name\":\"" + name + "\",\"url\":\"" + url + "\",\"expected\":\"" + status + "\",\"actual\":\"" + status + "\",\"passed\":true}";
    }

    private HttpRequest recordCheck(String code, String destination, String host, String source) {
        String body = "code=" + code + "&destination=" + URLEncoder.encode(destination, StandardCharsets.UTF_8)
                + "&host=" + URLEncoder.encode(host, StandardCharsets.UTF_8);
        return request("/api/check-link").header("Content-Type", FORM).header("Origin", source)
                .POST(HttpRequest.BodyPublishers.ofString(body)).build();
    }

    private void urlStream() throws Exception {
        List<String> inputs = List.of("https://docs.example/guide?a=1&b=2", "", "<b>literal text</b>",
                "https://support.example/guide", "https://support.example/guide");
        List<String> expectations = List.of("allowed", "invalid", "", "allowed", "disallowed");
        StringBuilder body = new StringBuilder("host=docs.example");
        for (int i = 0; i < inputs.size(); i++) {
            body.append("&url=").append(URLEncoder.encode(inputs.get(i), StandardCharsets.UTF_8));
            body.append("&expected=").append(expectations.get(i));
        }
        var actual = send(streamPost(body.toString(), origin), 200);
        String outside = "{\"input\":\"https://support.example/guide\",\"verdict\":\"disallowed\",\"reasonCode\":\"host_policy\","
                + "\"reason\":\"The URL is valid HTTPS but the rule allows only docs.example.\",";
        require(actual.body().equals("{\"allowed\":1,\"invalid\":2,\"disallowed\":2,\"total\":5,\"results\":["
                + "{\"input\":\"https://docs.example/guide?a=1&b=2\",\"verdict\":\"allowed\",\"reasonCode\":\"allowed\","
                + "\"reason\":\"The URL satisfies the HTTPS destination rules and matches docs.example.\",\"expected\":\"allowed\",\"matched\":true},"
                + "{\"input\":\"\",\"verdict\":\"invalid\",\"reasonCode\":\"blank\",\"reason\":\"Enter a destination URL.\","
                + "\"expected\":\"invalid\",\"matched\":true},"
                + "{\"input\":\"<b>literal text</b>\",\"verdict\":\"invalid\",\"reasonCode\":\"syntax\","
                + "\"reason\":\"The URL contains a malformed address or an unescaped character.\"},"
                + outside + "\"expected\":\"allowed\",\"matched\":false},"
                + outside + "\"expected\":\"disallowed\",\"matched\":true}],\"graded\":4,\"matched\":3}"), "ordered and graded stream");
        require(header(actual, "Content-Type").startsWith("application/json"), "stream returns JSON");
        var any = send(streamPost("host=&url=https%3A%2F%2Fother.example%2F", origin), 200);
        require(any.body().equals("{\"allowed\":1,\"invalid\":0,\"disallowed\":0,\"total\":1,\"results\":["
                + "{\"input\":\"https://other.example/\",\"verdict\":\"allowed\",\"reasonCode\":\"allowed\","
                + "\"reason\":\"The URL satisfies the HTTPS destination rules.\"}],\"graded\":0,\"matched\":0}"), "any valid HTTPS host");
        send(streamPost("host=&url=", origin), 200);
        send(streamPost("host=", origin), 400);
        send(streamPost("host=&host=&url=one", origin), 400);
        send(streamPost("host=&url=a&url=b&expected=invalid", origin), 400);
        send(streamPost("host=&url=a&expected=unknown", origin), 400);
        send(streamPost("host=unexpected.example&url=a", origin), 400);
        send(streamPost("host=&url=%zz", origin), 400);
        send(streamPost("host=" + "&url=".repeat(32), origin), 200);
        send(streamPost("host=" + "&url=".repeat(33), origin), 400);
        send(streamPost("host=&url=" + "z".repeat(8193), origin), 400);
        send(streamPost(body.toString(), "http://other.example"), 403);
        send(request("/api/stream").GET().build(), 405);
    }

    private HttpRequest streamPost(String data, String source) {
        return request("/api/stream").header("Content-Type", FORM).header("Origin", source)
                .POST(HttpRequest.BodyPublishers.ofString(data)).build();
    }

    private HttpRequest customPost(String data, String source, String type) {
        return request("/api/links").header("Content-Type", type).header("Origin", source)
                .POST(HttpRequest.BodyPublishers.ofString(data)).build();
    }

    private static String customForm(String destination, String approvedHost) {
        return "destination=" + URLEncoder.encode(destination, StandardCharsets.UTF_8)
                + "&approvedHost=" + URLEncoder.encode(approvedHost, StandardCharsets.UTF_8);
    }

    private static final class ReviewClock extends Clock {
        private volatile Instant now = Instant.parse("2026-01-15T12:00:00Z");
        @Override public ZoneId getZone() { return ZoneOffset.UTC; }
        @Override public Clock withZone(ZoneId zone) { return Clock.fixed(now, zone); }
        @Override public Instant instant() { return now; }
    }

    private HttpRequest.Builder request(String path) {
        return HttpRequest.newBuilder(URI.create(origin + path)).timeout(Duration.ofSeconds(5));
    }

    private HttpRequest post(String form, String tag, String source, String type) {
        var request = request("/api/run").header("Content-Type", type);
        if (tag != null) request.header("If-Match", tag);
        if (source != null) request.header("Origin", source);
        return request.POST(HttpRequest.BodyPublishers.ofString(form)).build();
    }

    private HttpResponse<String> state() throws Exception {
        return send(request("/api/state").GET().build(), 200);
    }

    private HttpResponse<String> send(HttpRequest request, int status) throws Exception {
        var response = client.send(request, HttpResponse.BodyHandlers.ofString());
        require(response.statusCode() == status, request.uri().getPath() + " returned " + response.statusCode() + ", expected " + status);
        return response;
    }

    private static String header(HttpResponse<?> response, String name) {
        return response.headers().firstValue(name).orElseThrow();
    }

    private static void require(boolean condition, String description) {
        if (!condition) throw new AssertionError(description);
    }
}
