package dev.shortener.app.analytics.recording;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.NullAndEmptySource;
import org.junit.jupiter.params.provider.ValueSource;

class ReferrerHostsTest {

    @ParameterizedTest
    @CsvSource({
            "https://news.example.com/article?id=42, news.example.com",
            "http://Example.COM, example.com",
            "https://user:secret@example.org:8443/p/a/t/h?q=mail%40x.com#frag, example.org",
            "https://example.com./x, example.com",
            "HTTPS://sub.Example.com:443?q=1, sub.example.com",
            "https://example.com#only-fragment, example.com",
            "https://bücher.example/path with spaces?x=y z, xn--bcher-kva.example",
            "'  https://padded.example/  ', padded.example",
            "http://192.0.2.10:8080/admin, 192.0.2.10",
            "http://[2001:DB8::1]:8080/x, [2001:db8::1]",
    })
    void keepsOnlyTheHost(String referer, String expectedHost) {
        assertThat(ReferrerHosts.hostOf(referer)).isEqualTo(expectedHost);
    }

    @ParameterizedTest
    @NullAndEmptySource
    @ValueSource(strings = {
            "not a url",
            "/relative/path?q=1",
            "//example.com/protocol-relative",
            "android-app://com.example.app/",
            "ftp://files.example.com/x",
            "javascript:alert(1)",
            "https:///no-host",
            "https://exa mple.com/",
            "https://exa_mple.com/",
            "http://[unterminated/x",
    })
    void rejectsUnusableReferrers(String referer) {
        assertThat(ReferrerHosts.hostOf(referer)).as("host of %s", referer).isNull();
    }

    @org.junit.jupiter.api.Test
    void rejectsHostsLongerThanTheColumn() {
        String longHost = "a".repeat(63) + "." + "b".repeat(63) + "." + "c".repeat(63) + "." + "d".repeat(63) + ".example";
        assertThat(ReferrerHosts.hostOf("https://" + longHost + "/")).isNull();
        String fitting = "a".repeat(63) + "." + "b".repeat(63) + ".example";
        assertThat(ReferrerHosts.hostOf("https://" + fitting + "/")).isEqualTo(fitting);
    }
}
