package dev.shortener.app.analytics.recording;

import java.net.IDN;
import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import dev.shortener.app.analytics.store.ClickEventStore;

/**
 * Reduces a {@code Referer} header to its host. Path, query, fragment, user info and port are
 * never kept, so no personal data that a full referrer URL can carry is stored. Anything that
 * is not an absolute {@code http}/{@code https} URL with a plausible host yields {@code null}.
 */
public final class ReferrerHosts {

    private static final Pattern ABSOLUTE_URL =
            Pattern.compile("^([A-Za-z][A-Za-z0-9+.-]*)://([^/?#\\\\]*)");
    private static final Pattern HOST_NAME = Pattern.compile("^[a-z0-9-]+(\\.[a-z0-9-]+)*$");
    private static final Pattern IPV6_LITERAL = Pattern.compile("^\\[[0-9a-f:.]+\\]$");

    private ReferrerHosts() {
    }

    /** Returns the lower-case host of {@code referer}, or {@code null} when there is no usable one. */
    public static String hostOf(String referer) {
        if (referer == null) {
            return null;
        }
        Matcher url = ABSOLUTE_URL.matcher(referer.strip());
        if (!url.find()) {
            return null;
        }
        String scheme = url.group(1).toLowerCase(Locale.ROOT);
        if (!scheme.equals("http") && !scheme.equals("https")) {
            return null;
        }
        String authority = url.group(2);
        String hostAndPort = authority.substring(authority.lastIndexOf('@') + 1);
        String host;
        if (hostAndPort.startsWith("[")) {
            int end = hostAndPort.indexOf(']');
            if (end < 0) {
                return null;
            }
            host = hostAndPort.substring(0, end + 1).toLowerCase(Locale.ROOT);
            return IPV6_LITERAL.matcher(host).matches() && fits(host) ? host : null;
        }
        int colon = hostAndPort.indexOf(':');
        host = colon < 0 ? hostAndPort : hostAndPort.substring(0, colon);
        if (host.endsWith(".")) {
            host = host.substring(0, host.length() - 1);
        }
        try {
            host = IDN.toASCII(host, IDN.ALLOW_UNASSIGNED).toLowerCase(Locale.ROOT);
        } catch (IllegalArgumentException notAHost) {
            return null;
        }
        return !host.isEmpty() && HOST_NAME.matcher(host).matches() && fits(host) ? host : null;
    }

    private static boolean fits(String host) {
        return host.length() <= ClickEventStore.MAX_REFERRER_HOST_LENGTH;
    }
}
