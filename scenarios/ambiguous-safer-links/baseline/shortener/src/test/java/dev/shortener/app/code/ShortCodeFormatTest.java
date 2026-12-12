package dev.shortener.app.code;

import static org.assertj.core.api.Assertions.assertThat;

import java.util.stream.Collectors;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.NullAndEmptySource;
import org.junit.jupiter.params.provider.ValueSource;

class ShortCodeFormatTest {

    @Test
    void alphabetIsTheSixtyTwoAsciiAlphanumericsWithoutDuplicates() {
        String alphabet = ShortCodeFormat.ALPHABET;
        assertThat(alphabet).hasSize(62);
        assertThat(alphabet.chars().distinct().count()).isEqualTo(62);
        assertThat(alphabet).matches("[0-9A-Za-z]+");
    }

    @Test
    void lengthIsSeven() {
        assertThat(ShortCodeFormat.LENGTH).isEqualTo(7);
    }

    @ParameterizedTest
    @ValueSource(strings = {"abc1234", "0000000", "zzzzzzz", "AbCdEf9", "Z0z9A1a"})
    void acceptsSevenAlphanumerics(String code) {
        assertThat(ShortCodeFormat.isWellFormed(code)).isTrue();
    }

    @ParameterizedTest
    @NullAndEmptySource
    @ValueSource(strings = {
        "abc123", "abc12345", "abc-123", "abc_123", "abc 123", " abc123", "abc123\n",
        "abc.123", "abc/123", "abc%201", "abcé23", "abc٣123", "ａbc1234", "api", "actuator"})
    void rejectsAnythingElse(String code) {
        assertThat(ShortCodeFormat.isWellFormed(code)).isFalse();
    }

    @Test
    void everyAlphabetCharacterIsAcceptedInEveryPosition() {
        for (char c : ShortCodeFormat.ALPHABET.toCharArray()) {
            String code = String.valueOf(c).repeat(ShortCodeFormat.LENGTH);
            assertThat(ShortCodeFormat.isWellFormed(code)).as(code).isTrue();
        }
    }

    @Test
    void noOtherAsciiCharacterIsAccepted() {
        String others = java.util.stream.IntStream.range(0, 128)
                .filter(c -> ShortCodeFormat.ALPHABET.indexOf(c) < 0)
                .mapToObj(c -> String.valueOf((char) c))
                .collect(Collectors.joining());
        for (char c : others.toCharArray()) {
            assertThat(ShortCodeFormat.isWellFormed("abc" + c + "123")).as("char %d", (int) c).isFalse();
        }
    }
}
