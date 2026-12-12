package dev.shortener.app.link;

import java.time.Clock;
import java.time.Instant;
import java.time.temporal.ChronoUnit;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.stereotype.Service;

import dev.shortener.app.code.CodeGenerator;
import dev.shortener.app.code.ShortCodeFormat;

/** Creates and looks up short links. */
@Service
public class LinkService {

    /** Retries after the first collision; the database unique constraint is the arbiter. */
    static final int MAX_RETRIES = 5;

    private static final Logger log = LoggerFactory.getLogger(LinkService.class);

    private final LinkRepository repository;
    private final CodeGenerator codeGenerator;
    private final DestinationUrlValidator urlValidator;
    private final Clock clock;

    public LinkService(LinkRepository repository, CodeGenerator codeGenerator,
            DestinationUrlValidator urlValidator, Clock clock) {
        this.repository = repository;
        this.codeGenerator = codeGenerator;
        this.urlValidator = urlValidator;
        this.clock = clock;
    }

    /**
     * Stores a new link for {@code url} under a fresh random code. The same URL submitted twice
     * gets two codes (no deduplication).
     *
     * @throws InvalidUrlException if the URL is not acceptable
     * @throws CodeSpaceExhaustedException if no free code was found within the retry budget
     */
    public Link create(String url) {
        urlValidator.validate(url);
        // PostgreSQL stores microseconds; truncate so the returned value equals the stored one.
        Instant createdAt = clock.instant().truncatedTo(ChronoUnit.MICROS);
        int attempts = MAX_RETRIES + 1;
        for (int attempt = 1; attempt <= attempts; attempt++) {
            String code = codeGenerator.next();
            try {
                Link link = repository.insert(code, url, createdAt);
                log.info("Created link code={}", code);
                return link;
            } catch (DuplicateKeyException collision) {
                log.warn("Short code collision code={} attempt={}/{}", code, attempt, attempts);
            }
        }
        throw new CodeSpaceExhaustedException(attempts);
    }

    /**
     * Returns the link for {@code code}. Malformed codes are rejected without a database query.
     *
     * @throws LinkNotFoundException if the code is malformed or unknown
     */
    public Link get(String code) {
        if (!ShortCodeFormat.isWellFormed(code)) {
            throw new LinkNotFoundException();
        }
        return repository.findByCode(code).orElseThrow(LinkNotFoundException::new);
    }
}
