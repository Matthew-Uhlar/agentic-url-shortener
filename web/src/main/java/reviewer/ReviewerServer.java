package reviewer;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import demo.Destinations;
import demo.Engine;
import demo.Json;
import demo.ReviewerLinks;
import demo.UrlStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.Executors;
import java.util.regex.Pattern;

public final class ReviewerServer {
    private static final Pattern SHORT_PATH = Pattern.compile("/s/[a-zA-Z0-9]{8}");
    private static final Pattern SHORT_CODE = Pattern.compile("[a-zA-Z0-9]{8}");
    private static final int MAX_RULE_FORM_BYTES = 512;
    // A 2048-character URL can expand to nine ASCII bytes per UTF-16 unit after form encoding.
    private static final int MAX_LINK_FORM_BYTES = 9 * 2048 + 512;
    private static final int MAX_CONNECTIONS = 32;
    private static final Set<String> LINK_ENDPOINTS = Set.of("/api/links", "/api/check-link");
    private static final String TOO_LONG = "The destination URL exceeds the 2,048-character limit.";

    static {
        // The JDK server reads these once, when its configuration class first loads during
        // HttpServer.create. Setting them here applies them to every start() unless the
        // command line or an earlier caller chose other values.
        System.getProperties().putIfAbsent("sun.net.httpserver.maxReqTime", "10");
        System.getProperties().putIfAbsent("jdk.httpserver.maxConnections", Integer.toString(MAX_CONNECTIONS));
    }

    private final Engine engine = new Engine();
    private final ReviewerLinks links;
    private final UrlStream.LocalLinks local;
    private final String epoch = UUID.randomUUID().toString();
    private final String authority;
    // Guarded by this: handlers run concurrently on the server's worker pool.
    private long sequence;
    private String latest = "null";

    private ReviewerServer(int port, ReviewerLinks links) {
        this.links = links;
        authority = "127.0.0.1:" + port;
        local = new UrlStream.LocalLinks(authority, links);
    }

    /** The first Java 21 update whose HttpServer rejects CR and LF in response header values. */
    static final Runtime.Version MINIMUM_RUNTIME = Runtime.Version.parse("21.0.10");

    static boolean supportedRuntime(Runtime.Version version) {
        return version.compareToIgnoreOptional(MINIMUM_RUNTIME) >= 0;
    }

    public static void main(String[] args) throws IOException {
        if (!supportedRuntime(Runtime.version())) {
            System.err.println("The reviewer needs Java " + MINIMUM_RUNTIME + " or later; this runtime is "
                    + Runtime.version() + ". Install a current Java 21 update and start it again.");
            System.exit(1);
        }
        int port = args.length == 0 ? 8765 : Integer.parseInt(args[0]);
        HttpServer server = start(port);
        System.out.println("Open http://127.0.0.1:" + server.getAddress().getPort() + "/");
    }

    static HttpServer start(int port) throws IOException {
        return start(port, new ReviewerLinks());
    }

    /**
     * The only listener setting besides the port. Unset means loopback, the desktop default. The
     * container image sets it to 0.0.0.0 so Docker can forward a host port; the Host check below
     * still accepts only 127.0.0.1:PORT, so publish the container port on the host's loopback
     * address with the same number (see docs/CONTAINER.md).
     */
    static final String BIND_PROPERTY = "reviewer.bindAddress";

    static InetSocketAddress listenAddress(String value, int port) throws IOException {
        if (value == null || value.isEmpty() || value.equals("127.0.0.1")) {
            return new InetSocketAddress(InetAddress.getByName("127.0.0.1"), port);
        }
        // The wildcard address, built without resolving any name.
        if (value.equals("0.0.0.0")) return new InetSocketAddress(port);
        throw new IllegalArgumentException(BIND_PROPERTY + " must be 127.0.0.1 or 0.0.0.0, not " + value);
    }

    static HttpServer start(int port, ReviewerLinks links) throws IOException {
        var address = listenAddress(System.getProperty(BIND_PROPERTY), port);
        HttpServer server = HttpServer.create(address, 16);
        var reviewer = new ReviewerServer(server.getAddress().getPort(), links);
        server.createContext("/", reviewer::handle);
        // One worker per permitted connection, so a stalled request cannot hold up other
        // requests. Daemon threads let the JVM exit after stop().
        server.setExecutor(Executors.newFixedThreadPool(MAX_CONNECTIONS, task -> {
            var thread = new Thread(task, "reviewer-http");
            thread.setDaemon(true);
            return thread;
        }));
        server.start();
        return server;
    }

    private void handle(HttpExchange exchange) throws IOException {
        try (exchange) {
            var headers = exchange.getResponseHeaders();
            headers.set("Cache-Control", "no-store");
            headers.set("X-Content-Type-Options", "nosniff");
            headers.set("Referrer-Policy", "no-referrer");
            headers.set("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                    + "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'");
            if (!List.of(authority).equals(exchange.getRequestHeaders().get("Host"))) {
                error(exchange, 403, "host_header", "Use the address printed by the launcher.");
                return;
            }
            if (exchange.getRequestURI().isAbsolute() || exchange.getRequestURI().getRawQuery() != null) {
                error(exchange, 404, "not_found", "Unknown address.");
                return;
            }
            String path = exchange.getRequestURI().getRawPath();
            switch (path) {
                case "/" -> asset(exchange, "index.html", "text/html");
                case "/app.js" -> asset(exchange, "app.js", "text/javascript");
                case "/custom-link.js" -> asset(exchange, "custom-link.js", "text/javascript");
                case "/url-list.js" -> asset(exchange, "url-list.js", "text/javascript");
                case "/stream.js" -> asset(exchange, "stream.js", "text/javascript");
                case "/tabs.js" -> asset(exchange, "tabs.js", "text/javascript");
                case "/scroll-cue.js" -> asset(exchange, "scroll-cue.js", "text/javascript");
                case "/style.css" -> asset(exchange, "style.css", "text/css");
                case "/api/state" -> {
                    if (method(exchange, "GET")) state(exchange);
                }
                case "/api/run" -> {
                    if (method(exchange, "POST")) run(exchange);
                }
                case "/api/check-link" -> {
                    if (method(exchange, "POST")) checkLink(exchange);
                }
                case "/api/stream" -> {
                    if (method(exchange, "POST")) testStream(exchange);
                }
                case "/api/links" -> {
                    if (method(exchange, "POST")) createLink(exchange);
                }
                default -> {
                    if (SHORT_PATH.matcher(path).matches()) resolveLink(exchange, path.substring(3));
                    else error(exchange, 404, "not_found", "Unknown address.");
                }
            }
        }
    }

    private synchronized void state(HttpExchange exchange) throws IOException {
        exchange.getResponseHeaders().set("ETag", tag());
        json(exchange, latest);
    }

    private void run(HttpExchange exchange) throws IOException {
        var values = readForm(exchange, Set.of("cutoff", "boundary", "host"), MAX_RULE_FORM_BYTES);
        if (values != null) runIfCurrent(exchange, values);
    }

    private void createLink(HttpExchange exchange) throws IOException {
        var fields = readForm(exchange, Set.of("destination", "approvedHost"), MAX_LINK_FORM_BYTES);
        if (fields == null) return;
        try {
            var created = links.create(fields.get("destination"), fields.get("approvedHost"));
            exchange.getResponseHeaders().set("Location", "/s/" + created.code());
            exchange.getResponseHeaders().set("Link-Expires-At", created.expiresAt().toString());
            send(exchange, 201, "text/plain", created.destination().getBytes(StandardCharsets.UTF_8));
        } catch (ReviewerLinks.Rejected rejected) {
            var decision = rejected.decision();
            error(exchange, 422, decision.reasonCode(), decision.reason());
        } catch (IllegalStateException full) {
            error(exchange, 503, "capacity", "This session has reached its link limit. Try again after a link expires.");
        }
    }

    private void resolveLink(HttpExchange exchange, String code) throws IOException {
        if (!Set.of("GET", "HEAD").contains(exchange.getRequestMethod())) {
            exchange.getResponseHeaders().set("Allow", "GET, HEAD");
            error(exchange, 405, "method", "Use GET or HEAD to resolve a short link.");
            return;
        }
        var result = links.resolve(code);
        if (result.status() == 500 && exchange.getRequestMethod().equals("GET")) {
            error(exchange, 500, "stored_destination", "The stored destination failed validation and was not sent.");
            return;
        }
        if (result.status() == 302) exchange.getResponseHeaders().set("Location", result.destination());
        exchange.sendResponseHeaders(result.status(), -1);
    }

    private void checkLink(HttpExchange exchange) throws IOException {
        var fields = readForm(exchange, Set.of("code", "destination", "host"), MAX_LINK_FORM_BYTES);
        if (fields == null) return;
        String code = fields.get("code");
        String expected = fields.get("destination");
        String host = fields.get("host");
        if (!SHORT_CODE.matcher(code).matches()) {
            error(exchange, 400, "code", "A short code is 8 letters or digits.");
            return;
        }
        if (expected.length() > Destinations.MAX_URL_LENGTH) {
            error(exchange, 400, "length", TOO_LONG);
            return;
        }
        if (!Set.of("", "docs.example", "support.example").contains(host)) {
            error(exchange, 400, "host_policy", "Choose no host policy, docs.example or support.example.");
            return;
        }
        // A local short link given as the destination is judged by, and compared with, where it points.
        var tested = UrlStream.test(expected, host.isEmpty() ? null : host, local);
        var decision = tested.decision();
        var redirect = links.resolve(code);
        // A local short link is compared by where it points. Session rows normally contain the
        // canonical destination returned at creation; otherwise compare with the canonical form.
        String target = tested.local() ? tested.redirect().destination() : expected;
        boolean matches = redirect.status() == 302 && (redirect.destination().equals(target)
                || (Destinations.inspect(target, null).allowed()
                    && redirect.destination().equals(Destinations.canonical(target))));
        json(exchange, Json.encode(Map.of("code", code, "destination", expected,
                "verdict", decision.verdict(), "reason", decision.reason(),
                "status", redirect.status(), "actualDestination", redirect.destination(),
                "redirectMatches", matches)));
    }

    private void testStream(HttpExchange exchange) throws IOException {
        final int maxRows = UrlStream.MAX_ROWS;
        final int maxLinks = UrlStream.MAX_SESSION_LINKS;
        final int maxLength = 8192;
        byte[] body = readBody(exchange, maxRows * (9 * maxLength + 32) + maxLinks * 16 + 64);
        if (body == null) return;
        var inputs = new ArrayList<String>();
        var expected = new ArrayList<String>();
        var codes = new ArrayList<String>();
        String host = null;
        try {
            for (var field : new String(body, StandardCharsets.UTF_8).split("&", 2 * maxRows + maxLinks + 2)) {
                var pair = field.split("=", 2);
                if (pair.length != 2 || pair[1].contains("&")) throw new IllegalArgumentException();
                String value = URLDecoder.decode(pair[1], StandardCharsets.UTF_8);
                if (pair[0].equals("url") && inputs.size() < maxRows && value.length() <= maxLength) {
                    inputs.add(value);
                } else if (pair[0].equals("expected") && expected.size() < maxRows
                        && Set.of("", "allowed", "invalid", "disallowed").contains(value)) {
                    expected.add(value);
                } else if (pair[0].equals("link") && codes.size() < maxLinks && SHORT_CODE.matcher(value).matches()) {
                    codes.add(value);
                } else if (pair[0].equals("host") && host == null && Set.of("", "docs.example", "support.example").contains(value)) {
                    host = value;
                } else throw new IllegalArgumentException();
            }
            if (host == null) throw new IllegalArgumentException();
            json(exchange, UrlStream.evaluate(inputs, host, expected.isEmpty() ? null : expected, local, codes));
        } catch (IllegalArgumentException invalid) {
            error(exchange, 400, "Choose a host policy and supply up to 32 URL rows of up to 8192 characters each with matching expectations, "
                    + "plus up to 1024 session link codes, with at least one row or code.");
        }
    }

    private byte[] readBody(HttpExchange exchange, int limit) throws IOException {
        var headers = exchange.getRequestHeaders();
        if (!List.of("http://" + authority).equals(headers.get("Origin"))) {
            error(exchange, 403, "origin", "Submit this form from the local reviewer page.");
            return null;
        }
        var types = headers.get("Content-Type");
        if (types == null || types.size() != 1 || !Set.of("application/x-www-form-urlencoded",
                "application/x-www-form-urlencoded;charset=utf-8", "application/x-www-form-urlencoded; charset=utf-8")
                .contains(types.getFirst().toLowerCase(Locale.ROOT))) {
            error(exchange, 415, "content_type", "Use a URL-encoded form.");
            return null;
        }
        byte[] body = exchange.getRequestBody().readNBytes(limit + 1);
        if (body.length > limit) {
            // On the link endpoints only the destination can make the form this large.
            error(exchange, 413, "length", LINK_ENDPOINTS.contains(exchange.getRequestURI().getRawPath())
                    ? TOO_LONG : "Form is too large.");
            return null;
        }
        return body;
    }

    private Map<String, String> readForm(HttpExchange exchange, Set<String> fields, int limit) throws IOException {
        byte[] body = readBody(exchange, limit);
        if (body == null) return null;
        Map<String, String> values = new HashMap<>();
        try {
            for (String field : new String(body, StandardCharsets.UTF_8).split("&", fields.size() + 2)) {
                String[] pair = field.split("=", 2);
                if (pair.length != 2 || values.put(pair[0], URLDecoder.decode(pair[1], StandardCharsets.UTF_8)) != null) {
                    throw new IllegalArgumentException();
                }
            }
            if (!values.keySet().equals(fields)) {
                throw new IllegalArgumentException();
            }
        } catch (IllegalArgumentException invalid) {
            error(exchange, 400, "fields", "Supply each required field once.");
            return null;
        }
        return values;
    }

    private synchronized void runIfCurrent(HttpExchange exchange, Map<String, String> values) throws IOException {
        var condition = exchange.getRequestHeaders().get("If-Match");
        if (condition == null) {
            error(exchange, 428, "Load the current run before submitting.");
            return;
        }
        if (!List.of(tag()).equals(condition)) {
            error(exchange, 412, "The current run has changed.");
            return;
        }
        try {
            latest = engine.run(values.get("cutoff"), values.get("boundary"), values.get("host"));
        } catch (IllegalArgumentException invalid) {
            error(exchange, 400, "Check the UTC time, cutoff behavior and allowed host.");
            return;
        }
        sequence++;
        exchange.getResponseHeaders().set("ETag", tag());
        json(exchange, latest);
    }

    private String tag() {
        return "\"" + epoch + "-" + sequence + "\"";
    }

    private static boolean method(HttpExchange exchange, String allowed) throws IOException {
        if (allowed.equals(exchange.getRequestMethod())) return true;
        exchange.getResponseHeaders().set("Allow", allowed);
        error(exchange, 405, "method", "Method is unavailable here.");
        return false;
    }

    private static void asset(HttpExchange exchange, String name, String type) throws IOException {
        if (!method(exchange, "GET")) return;
        try (InputStream input = ReviewerServer.class.getResourceAsStream("/ui/" + name)) {
            if (input == null) {
                error(exchange, 500, "The reviewer page is missing. Restart with the launcher.");
                return;
            }
            send(exchange, 200, type, input.readAllBytes());
        }
    }

    private static void json(HttpExchange exchange, String body) throws IOException {
        send(exchange, 200, "application/json", body.getBytes(StandardCharsets.UTF_8));
    }

    private static void error(HttpExchange exchange, int status, String message) throws IOException {
        error(exchange, status, "error", message);
    }

    /**
     * Link endpoints answer with JSON: error is a fixed headline, reason the specific human-readable
     * cause and reasonCode a stable identifier. Other endpoints keep a plain-text message.
     */
    private static void error(HttpExchange exchange, int status, String code, String reason) throws IOException {
        String path = exchange.getRequestURI().getRawPath();
        if (!LINK_ENDPOINTS.contains(path)) {
            send(exchange, status, "text/plain", reason.getBytes(StandardCharsets.UTF_8));
            return;
        }
        var body = new LinkedHashMap<String, Object>();
        body.put("error", path.equals("/api/links") ? "The short link was not created." : "The link was not checked.");
        body.put("reasonCode", code);
        body.put("reason", reason);
        send(exchange, status, "application/json", Json.encode(body).getBytes(StandardCharsets.UTF_8));
    }

    private static void send(HttpExchange exchange, int status, String type, byte[] bytes) throws IOException {
        exchange.getResponseHeaders().set("Content-Type", type + "; charset=utf-8");
        exchange.sendResponseHeaders(status, bytes.length);
        exchange.getResponseBody().write(bytes);
    }
}
