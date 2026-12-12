package dev.shortener.app.link;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.Optional;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.dao.DuplicateKeyException;

import dev.shortener.app.code.CodeGenerator;

class LinkServiceTest {

    private static final Instant NOW = Instant.parse("2026-01-02T03:04:05.123456789Z");

    private final LinkRepository repository = mock(LinkRepository.class);
    private final CodeGenerator generator = mock(CodeGenerator.class);
    private final LinkService service = new LinkService(repository, generator, new DestinationUrlValidator(),
            Clock.fixed(NOW, ZoneOffset.UTC));

    @Test
    void createStoresWithMicrosecondTimestamp() {
        when(generator.next()).thenReturn("abcdefg");
        Instant stored = Instant.parse("2026-01-02T03:04:05.123456Z");
        Link link = new Link(1, "abcdefg", "https://example.com", stored);
        when(repository.insert("abcdefg", "https://example.com", stored)).thenReturn(link);

        assertThat(service.create("https://example.com")).isEqualTo(link);
    }

    @Test
    void retriesAfterCollisionWithFreshCode() {
        when(generator.next()).thenReturn("aaaaaaa", "bbbbbbb");
        when(repository.insert(eq("aaaaaaa"), anyString(), any())).thenThrow(new DuplicateKeyException("dup"));
        Link link = new Link(2, "bbbbbbb", "https://example.com", NOW);
        when(repository.insert(eq("bbbbbbb"), anyString(), any())).thenReturn(link);

        assertThat(service.create("https://example.com").code()).isEqualTo("bbbbbbb");
    }

    @Test
    void givesUpAfterFiveRetries() {
        when(generator.next()).thenReturn("aaaaaaa");
        when(repository.insert(anyString(), anyString(), any())).thenThrow(new DuplicateKeyException("dup"));

        assertThatThrownBy(() -> service.create("https://example.com"))
                .isInstanceOf(CodeSpaceExhaustedException.class);
        verify(generator, times(1 + LinkService.MAX_RETRIES)).next();
        verify(repository, times(1 + LinkService.MAX_RETRIES)).insert(anyString(), anyString(), any());
    }

    @Test
    void invalidUrlIsRejectedBeforeAnyCodeIsDrawn() {
        assertThatThrownBy(() -> service.create("ftp://example.com"))
                .isInstanceOf(InvalidUrlException.class);
        verifyNoInteractions(generator, repository);
    }

    @ParameterizedTest
    @ValueSource(strings = {"", "abc", "abcdefgh", "abc-efg", "api", "actuator"})
    void malformedCodesNeverReachTheDatabase(String code) {
        assertThatThrownBy(() -> service.get(code)).isInstanceOf(LinkNotFoundException.class);
        verifyNoInteractions(repository);
    }

    @Test
    void unknownWellFormedCodeIsNotFound() {
        when(repository.findByCode("abcdefg")).thenReturn(Optional.empty());
        assertThatThrownBy(() -> service.get("abcdefg")).isInstanceOf(LinkNotFoundException.class);
    }
}
