package demo;

import java.net.URI;
import java.net.URISyntaxException;
import java.util.Locale;
import java.util.regex.Pattern;

/** Shared HTTPS destination policy for rule checks and reviewer-created links. */
public final class Destinations {
    public record Decision(String verdict, String reasonCode, String reason) {
        public boolean allowed() {
            return verdict.equals("allowed");
        }
    }

    public static final int MAX_URL_LENGTH = 2048;
    private static final Pattern DNS_NAME = Pattern.compile(
        "(?i)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\\.)*[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?");
    private static final Pattern ENCODED_CONTROL = Pattern.compile("(?i)%(?:[01][0-9a-f]|7f)");
    private static final Pattern BAD_ESCAPE = Pattern.compile("%(?![0-9A-Fa-f]{2})");
    private static final Pattern UNPAIRED_SURROGATE = Pattern.compile("[\\p{Cs}]");
    private static final Pattern ENCODED_DOT = Pattern.compile("%2[eE]");

    private Destinations() {}

    static boolean isDnsName(String host) {
        return host != null && host.length() <= 253 && DNS_NAME.matcher(host).matches();
    }

    /** A null allowedHost permits any DNS host that satisfies the same URL policy. */
    public static boolean allowsHttps(String destination, String allowedHost) {
        return inspect(destination, allowedHost).allowed();
    }

    public static Decision inspect(String destination, String allowedHost) {
        if (destination == null || destination.isBlank()) {
            return invalid("blank", "Enter a destination URL.");
        }
        if (destination.length() > MAX_URL_LENGTH) {
            return invalid("length", "The URL exceeds the 2,048-character limit.");
        }
        if (destination.chars().anyMatch(Character::isISOControl) || ENCODED_CONTROL.matcher(destination).find()) {
            return invalid("control", "The URL contains a control character or an encoded control character.");
        }
        if (destination.codePoints().anyMatch(c -> Character.getType(c) == Character.FORMAT)) {
            return invalid("format", "The URL contains an invisible formatting character, such as a bidirectional override.");
        }
        if (BAD_ESCAPE.matcher(destination).find() || UNPAIRED_SURROGATE.matcher(destination).find()) {
            return invalid("encoding", "Use two hexadecimal digits after each percent sign and valid Unicode characters.");
        }

        URI uri;
        try {
            uri = new URI(destination);
        } catch (URISyntaxException invalid) {
            return invalid("syntax", "The URL contains a malformed address or an unescaped character.");
        }
        if (uri.toASCIIString().length() > MAX_URL_LENGTH) {
            return invalid("length", "The URL exceeds the 2,048-character limit after URL encoding.");
        }
        if (!asciiEqualsIgnoreCase("https", uri.getScheme())) {
            return invalid("scheme", "Use an absolute URL beginning with https://.");
        }
        String authority = uri.getRawAuthority();
        if (authority == null) return invalid("host", "Provide a DNS hostname after https://.");
        if (authority.indexOf('@') >= 0) {
            return invalid("credentials", "Remove the username or password from the URL.");
        }
        String host = uri.getHost();
        if (!isDnsName(host)) {
            return invalid("host", "Use an ASCII DNS hostname, including Punycode for international names.");
        }
        if (!asciiEqualsIgnoreCase(authority, host) && !asciiEqualsIgnoreCase(authority, host + ":443")) {
            return invalid("port", "Omit the port or specify the default HTTPS port 443.");
        }
        if (hasDotSegment(uri.getRawPath())) {
            return invalid("dot_segment", "Remove '.' and '..' path segments, including the encoded forms %2e and %2E.");
        }
        if (allowedHost != null && !isDnsName(allowedHost)) {
            return new Decision("disallowed", "host_policy", "The approved host must be an ASCII DNS hostname.");
        }
        if (allowedHost != null && !asciiEqualsIgnoreCase(host, allowedHost)) {
            return new Decision("disallowed", "host_policy", "The URL is valid HTTPS but the rule allows only " + allowedHost + ".");
        }
        String reason = allowedHost == null ? "The URL satisfies the HTTPS destination rules."
            : "The URL satisfies the HTTPS destination rules and matches " + allowedHost + ".";
        return new Decision("allowed", "allowed", reason);
    }

    /**
     * The exact string the shortener stores and sends in Location: lower-case scheme and host, no
     * :443, and non-ASCII path, query and fragment characters percent-encoded. Repairs nothing else;
     * the destination must already pass {@link #inspect} without a host policy.
     */
    public static String canonical(String destination) {
        var decision = inspect(destination, null);
        if (!decision.allowed()) throw new IllegalArgumentException(decision.reason());
        return canonicalAfterValidation(destination);
    }

    private static String canonicalAfterValidation(String destination) {
        URI uri = URI.create(destination);
        String text = "https://" + uri.getHost().toLowerCase(Locale.ROOT) + uri.getRawPath()
            + (uri.getRawQuery() == null ? "" : "?" + uri.getRawQuery())
            + (uri.getRawFragment() == null ? "" : "#" + uri.getRawFragment());
        return URI.create(text).toASCIIString();
    }

    /** True only for a destination that passes inspect and is already in canonical form. */
    public static boolean isCanonical(String destination) {
        return inspect(destination, null).allowed() && canonicalAfterValidation(destination).equals(destination);
    }

    private static boolean hasDotSegment(String rawPath) {
        if (rawPath == null) return false;
        for (String segment : ENCODED_DOT.matcher(rawPath).replaceAll(".").split("/", -1)) {
            if (segment.equals(".") || segment.equals("..")) return true;
        }
        return false;
    }

    /** Case-insensitive for ASCII letters only: any non-ASCII character never matches. */
    static boolean asciiEqualsIgnoreCase(String a, String b) {
        return a != null && b != null && a.chars().allMatch(c -> c < 128) && b.chars().allMatch(c -> c < 128)
            && a.toLowerCase(Locale.ROOT).equals(b.toLowerCase(Locale.ROOT));
    }

    private static Decision invalid(String code, String reason) {
        return new Decision("invalid", code, reason);
    }
}
