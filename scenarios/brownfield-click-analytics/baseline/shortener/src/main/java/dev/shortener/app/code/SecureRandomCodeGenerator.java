package dev.shortener.app.code;

import java.security.SecureRandom;
import java.util.Objects;
import java.util.random.RandomGenerator;

/**
 * Draws each character uniformly from {@link ShortCodeFormat#ALPHABET} using a
 * cryptographically strong source, so codes cannot be predicted or enumerated from
 * previously issued ones. Thread safe when the underlying source is (SecureRandom is).
 */
public final class SecureRandomCodeGenerator implements CodeGenerator {

    private final RandomGenerator random;

    public SecureRandomCodeGenerator() {
        this(new SecureRandom());
    }

    /** Uses the given source; intended for tests that need a deterministic sequence. */
    public SecureRandomCodeGenerator(RandomGenerator random) {
        this.random = Objects.requireNonNull(random, "random");
    }

    @Override
    public String next() {
        char[] code = new char[ShortCodeFormat.LENGTH];
        int alphabetSize = ShortCodeFormat.ALPHABET.length();
        for (int i = 0; i < code.length; i++) {
            // nextInt(bound) is unbiased (rejection sampling), unlike nextInt() % bound.
            code[i] = ShortCodeFormat.ALPHABET.charAt(random.nextInt(alphabetSize));
        }
        return new String(code);
    }
}
