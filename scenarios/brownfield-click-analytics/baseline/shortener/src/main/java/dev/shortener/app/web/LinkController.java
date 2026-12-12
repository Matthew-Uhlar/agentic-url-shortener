package dev.shortener.app.web;

import java.io.IOException;
import java.net.URI;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import tools.jackson.databind.JsonNode;

import dev.shortener.app.link.Link;
import dev.shortener.app.link.LinkService;

/** Management API: create a link and read it back. */
@RestController
@RequestMapping("/api/links")
public class LinkController {

    private final LinkService links;
    private final JsonBodyReader bodyReader;
    private final ShortUrlBuilder shortUrls;

    public LinkController(LinkService links, JsonBodyReader bodyReader, ShortUrlBuilder shortUrls) {
        this.links = links;
        this.bodyReader = bodyReader;
        this.shortUrls = shortUrls;
    }

    @PostMapping
    public ResponseEntity<LinkResponse> create(HttpServletRequest request) throws IOException {
        JsonNode body = bodyReader.readObject(request);
        Link link = links.create(stringField(body, "url"));
        return ResponseEntity.created(URI.create("/api/links/" + link.code()))
                .body(LinkResponse.of(link, shortUrls));
    }

    @GetMapping("/{code}")
    public LinkResponse get(@PathVariable String code) {
        return LinkResponse.of(links.get(code), shortUrls);
    }

    /** Returns the field when it is a JSON string; null when absent, null or another type. */
    private static String stringField(JsonNode body, String name) {
        JsonNode value = body.get(name);
        return value != null && value.isString() ? value.stringValue() : null;
    }
}
