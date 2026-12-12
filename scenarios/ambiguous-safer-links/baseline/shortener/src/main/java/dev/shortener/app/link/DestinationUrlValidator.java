package dev.shortener.app.link;

import java.net.URI;
import java.net.URISyntaxException;
import java.util.Locale;
import java.util.Set;

import org.springframework.stereotype.Component;

/**
 * Checks that a destination is an absolute {@code http}/{@code https} URL with a host part and
 * at most {@value #MAX_LENGTH} characters. Purely syntactic: the destination is never fetched.
 */
@Component
public class DestinationUrlValidator {

    public static final int MAX_LENGTH = 2048;

    private static final Set<String> ALLOWED_SCHEMES = Set.of("http", "https");

    /**
     * Returns the parsed URL.
     *
     * @throws InvalidUrlException with a client-safe reason when the URL is not acceptable
     */
    public URI validate(String url) {
        if (url == null || url.isEmpty()) {
            throw new InvalidUrlException("url is required");
        }
        if (url.length() > MAX_LENGTH) {
            throw new InvalidUrlException("url must be at most " + MAX_LENGTH + " characters");
        }
        URI uri;
        try {
            uri = new URI(url);
        } catch (URISyntaxException e) {
            throw new InvalidUrlException("url is not a valid URI");
        }
        if (!uri.isAbsolute() || uri.isOpaque()) {
            throw new InvalidUrlException("url must be absolute");
        }
        if (!ALLOWED_SCHEMES.contains(uri.getScheme().toLowerCase(Locale.ROOT))) {
            throw new InvalidUrlException("url scheme must be http or https");
        }
        if (!hasHost(uri)) {
            throw new InvalidUrlException("url must have a host");
        }
        return uri;
    }

    /**
     * {@link URI#getHost()} is null for hosts outside RFC 2396 hostname syntax (for example
     * numeric forms such as {@code 2130706433}) even though browsers accept them, so this looks at
     * the raw authority instead: something must remain after removing user info and port.
     */
    private static boolean hasHost(URI uri) {
        String authority = uri.getRawAuthority();
        if (authority == null) {
            return false;
        }
        String hostAndPort = authority.substring(authority.lastIndexOf('@') + 1);
        if (hostAndPort.startsWith("[")) {
            return hostAndPort.indexOf(']') > 1;
        }
        int colon = hostAndPort.indexOf(':');
        String host = colon < 0 ? hostAndPort : hostAndPort.substring(0, colon);
        return !host.isEmpty();
    }
}
