package dev.shortener.app.link;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.NullAndEmptySource;
import org.junit.jupiter.params.provider.ValueSource;

class DestinationUrlValidatorTest {

    private final DestinationUrlValidator validator = new DestinationUrlValidator();

    @ParameterizedTest
    @ValueSource(strings = {
        "http://example.com", "https://example.com/", "HTTPS://EXAMPLE.COM/A", "https://example.com:8443/x?y=1#z",
        "http://[2001:db8::1]/", "http://93.184.216.34/", "https://xn--bcher-kva.example/", "http://2130706433/"})
    void accepts(String url) {
        assertThat(validator.validate(url).toString()).isEqualTo(url);
    }

    @ParameterizedTest
    @NullAndEmptySource
    @ValueSource(strings = {
        "example.com", "/path", "//example.com", "ftp://example.com", "file:///etc/passwd", "javascript:alert(1)",
        "mailto:x@example.com", "http://", "http:///x", "http://:80/", "https://user@:443/", "http://[]/",
        "http://exa mple.com", "http://example.com/\u0000", "http://example.com/<x>"})
    void rejects(String url) {
        assertThatThrownBy(() -> validator.validate(url)).isInstanceOf(InvalidUrlException.class);
    }

    @org.junit.jupiter.api.Test
    void enforcesMaximumLength() {
        String prefix = "https://example.com/";
        String atLimit = prefix + "a".repeat(DestinationUrlValidator.MAX_LENGTH - prefix.length());
        assertThat(validator.validate(atLimit)).isNotNull();
        assertThatThrownBy(() -> validator.validate(atLimit + "a"))
                .isInstanceOf(InvalidUrlException.class)
                .hasMessageContaining("2048");
    }
}
