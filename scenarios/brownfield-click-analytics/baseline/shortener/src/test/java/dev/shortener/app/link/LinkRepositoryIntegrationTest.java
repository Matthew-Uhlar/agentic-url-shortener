package dev.shortener.app.link;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.time.Instant;
import java.time.temporal.ChronoUnit;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.dao.DuplicateKeyException;

import dev.shortener.app.code.CodeGenerator;
import dev.shortener.app.web.IntegrationTest;

@IntegrationTest
class LinkRepositoryIntegrationTest {

    @Autowired
    LinkRepository repository;

    @Autowired
    CodeGenerator codes;

    @Test
    void roundTripsLinks() {
        String code = codes.next();
        Instant createdAt = Instant.now().truncatedTo(ChronoUnit.MICROS);
        Link inserted = repository.insert(code, "https://example.com/round-trip", createdAt);

        assertThat(inserted.id()).isPositive();
        assertThat(repository.findByCode(code)).contains(inserted);
    }

    @Test
    void duplicateCodeIsRejectedByTheDatabase() {
        String code = codes.next();
        repository.insert(code, "https://example.com/1", Instant.now());
        assertThatThrownBy(() -> repository.insert(code, "https://example.com/2", Instant.now()))
                .isInstanceOf(DuplicateKeyException.class);
    }

    @Test
    void schemaEnforcesCodeFormatAndUrlLength() {
        assertThatThrownBy(() -> repository.insert("bad-cod", "https://example.com", Instant.now()))
                .isInstanceOf(DataIntegrityViolationException.class);
        assertThatThrownBy(() -> repository.insert(codes.next(), "x".repeat(2049), Instant.now()))
                .isInstanceOf(DataIntegrityViolationException.class);
    }

    @Test
    void lookupIsCaseSensitive() {
        String code = "aBcDeF" + codes.next().charAt(0);
        repository.insert(code, "https://example.com/case", Instant.now());
        assertThat(repository.findByCode(code.toUpperCase())).isEmpty();
    }
}
