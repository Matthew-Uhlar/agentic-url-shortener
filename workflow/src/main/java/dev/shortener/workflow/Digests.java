package dev.shortener.workflow;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.util.regex.Pattern;

/** SHA-256 helpers. Every digest the workflow binds is lower-case hex of the exact bytes. */
public final class Digests {
    private static final Pattern HEX64 = Pattern.compile("[0-9a-f]{64}");

    private Digests() {}

    public static String sha256(byte[] data) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(data));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    public static String sha256(Path file) throws IOException {
        return sha256(Files.readAllBytes(file));
    }

    public static boolean isDigest(String value) {
        return value != null && HEX64.matcher(value).matches();
    }
}
