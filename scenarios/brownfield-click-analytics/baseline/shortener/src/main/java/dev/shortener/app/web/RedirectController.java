package dev.shortener.app.web;

import java.net.URI;
import java.util.Set;

import org.springframework.http.CacheControl;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RestController;

import dev.shortener.app.link.Link;
import dev.shortener.app.link.LinkNotFoundException;
import dev.shortener.app.link.LinkService;

/** Public redirect endpoint: {@code GET /{code}}. */
@RestController
public class RedirectController {

    /** First path segments owned by the API and operations endpoints; never short codes. */
    static final Set<String> RESERVED_SEGMENTS = Set.of("api", "actuator");

    private final LinkService links;

    public RedirectController(LinkService links) {
        this.links = links;
    }

    @GetMapping("/{code}")
    public ResponseEntity<Void> redirect(@PathVariable String code) {
        if (RESERVED_SEGMENTS.contains(code)) {
            throw new LinkNotFoundException();
        }
        Link link = links.get(code);
        return ResponseEntity.status(HttpStatus.FOUND)
                .location(URI.create(link.url()))
                .cacheControl(CacheControl.noStore())
                .build();
    }
}
