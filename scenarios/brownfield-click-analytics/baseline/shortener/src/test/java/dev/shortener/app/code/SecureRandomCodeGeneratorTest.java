package dev.shortener.app.code;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatNullPointerException;

import java.util.HashSet;
import java.util.Random;
import java.util.Set;

import org.junit.jupiter.api.Test;

class SecureRandomCodeGeneratorTest {

    private final CodeGenerator generator = new SecureRandomCodeGenerator();

    @Test
    void generatesWellFormedCodes() {
        for (int i = 0; i < 10_000; i++) {
            String code = generator.next();
            assertThat(code).hasSize(ShortCodeFormat.LENGTH);
            assertThat(ShortCodeFormat.isWellFormed(code)).as(code).isTrue();
        }
    }

    @Test
    void codesAreDistinctInPractice() {
        Set<String> seen = new HashSet<>();
        for (int i = 0; i < 100_000; i++) {
            seen.add(generator.next());
        }
        // Birthday bound for 1e5 draws from 62^7: expected collisions ~0.0014.
        assertThat(seen).hasSizeGreaterThanOrEqualTo(99_999);
    }

    @Test
    void charactersAreRoughlyUniformAcrossTheAlphabet() {
        int alphabetSize = ShortCodeFormat.ALPHABET.length();
        long[] counts = new long[alphabetSize];
        int codes = 20_000;
        for (int i = 0; i < codes; i++) {
            for (char c : generator.next().toCharArray()) {
                counts[ShortCodeFormat.ALPHABET.indexOf(c)]++;
            }
        }
        double expected = (double) codes * ShortCodeFormat.LENGTH / alphabetSize;
        double chiSquare = 0;
        for (long count : counts) {
            assertThat(count).as("every character occurs").isPositive();
            chiSquare += (count - expected) * (count - expected) / expected;
        }
        // 61 degrees of freedom; the 99.99th percentile is about 117. A biased generator
        // (for example modulo bias or a missing character) lands far above this.
        assertThat(chiSquare).isLessThan(117.0);
    }

    @Test
    void sameSeedGivesSameSequence() {
        CodeGenerator a = new SecureRandomCodeGenerator(new Random(42));
        CodeGenerator b = new SecureRandomCodeGenerator(new Random(42));
        for (int i = 0; i < 100; i++) {
            assertThat(a.next()).isEqualTo(b.next());
        }
    }

    @Test
    void rejectsNullSource() {
        assertThatNullPointerException().isThrownBy(() -> new SecureRandomCodeGenerator(null));
    }
}
