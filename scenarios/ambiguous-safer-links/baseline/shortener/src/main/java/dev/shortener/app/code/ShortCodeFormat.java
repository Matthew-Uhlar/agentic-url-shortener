package dev.shortener.app.code;

/**
 * The public short-code format: exactly {@value #LENGTH} characters from {@code [0-9A-Za-z]}.
 *
 * <p>62^7 (about 3.5 * 10^12) possible codes keeps random collisions rare for any realistic
 * number of links while staying short enough to type.
 */
public final class ShortCodeFormat {

    /** Allowed characters, in a fixed order; index = digit value. */
    public static final String ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz";

    /** Number of characters in every code. */
    public static final int LENGTH = 7;

    private ShortCodeFormat() {
    }

    /**
     * Returns whether {@code candidate} is a well-formed code. Cheap and allocation free, so
     * callers can reject malformed input before touching storage.
     */
    public static boolean isWellFormed(CharSequence candidate) {
        if (candidate == null || candidate.length() != LENGTH) {
            return false;
        }
        for (int i = 0; i < LENGTH; i++) {
            if (!isAlphabetChar(candidate.charAt(i))) {
                return false;
            }
        }
        return true;
    }

    private static boolean isAlphabetChar(char c) {
        return (c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z');
    }
}
