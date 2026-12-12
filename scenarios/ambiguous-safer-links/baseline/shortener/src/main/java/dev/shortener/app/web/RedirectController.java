package dev.shortener.app.web;

import java.net.URI;
import java.util.Set;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.CacheControl;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RestController;

import dev.shortener.app.analytics.recording.ClickRecorder;
import dev.shortener.app.link.Link;
import dev.shortener.app.link.LinkNotFoundException;
import dev.shortener.app.link.LinkService;

/**
 * Public redirect endpoint: {@code GET /{code}}. A successful redirect records one click
 * asynchronously; recording never delays or fails the redirect. Unknown and malformed codes
 * (404) record nothing.
 */
@RestController
public class RedirectController {

    /** First path segments owned by the API and operations endpoints; never short codes. */
    static final Set<String> RESERVED_SEGMENTS = Set.of("api", "actuator");

    private static final Logger log = LoggerFactory.getLogger(RedirectController.class);

    private final LinkService links;
    private final ClickRecorder clicks;

    public RedirectController(LinkService links, ClickRecorder clicks) {
        this.links = links;
        this.clicks = clicks;
    }

    @GetMapping("/{code}")
    public ResponseEntity<Void> redirect(@PathVariable String code,
            @RequestHeader(name = HttpHeaders.REFERER, required = false) String referer) {
        if (RESERVED_SEGMENTS.contains(code)) {
            throw new LinkNotFoundException();
        }
        Link link = links.get(code);
        try {
            clicks.record(link.id(), referer);
        } catch (RuntimeException e) {
            log.warn("Click not recorded for code={}: {}", code, e.toString());
        }
        return ResponseEntity.status(HttpStatus.FOUND)
                .location(URI.create(link.url()))
                .cacheControl(CacheControl.noStore())
                .build();
    }
}
