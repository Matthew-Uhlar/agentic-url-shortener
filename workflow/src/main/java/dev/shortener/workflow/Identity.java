package dev.shortener.workflow;

import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.UUID;
import java.util.regex.Pattern;

/** Actor identities: lower-case ASCII names such as {@code codex}, {@code owner} or {@code claude}. */
public final class Identity {
    private static final Pattern VALID = Pattern.compile("[a-z][a-z0-9._-]{0,63}");

    private Identity() {}

    /**
     * The local operator is the OS account running this worker. Bind it per run without
     * putting a workstation login in exported traces. A shared account is one operator.
     */
    static String localOperator(UUID run) {
        return ProcessHandle.current().info().user().filter(user -> !user.isBlank())
                .map(user -> Digests.sha256((run + "/" + user).getBytes(StandardCharsets.UTF_8)))
                .orElse(null);
    }

    public static String normalize(String raw) {
        return raw == null ? "" : raw.strip().toLowerCase(Locale.ROOT);
    }

    public static String require(String raw, String what) {
        String id = normalize(raw);
        if (!VALID.matcher(id).matches()) {
            throw new IllegalArgumentException(what + " must be a simple lower-case name");
        }
        return id;
    }
}
