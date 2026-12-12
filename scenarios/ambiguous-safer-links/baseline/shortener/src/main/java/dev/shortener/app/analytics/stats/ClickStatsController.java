package dev.shortener.app.analytics.stats;

import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RestController;

/**
 * {@code GET /api/links/{code}/stats}. Unknown or malformed codes raise
 * {@link dev.shortener.app.link.LinkNotFoundException}, which the global problem handler maps
 * to {@code 404}; malformed codes are rejected before any SQL.
 */
@RestController
public class ClickStatsController {

    private final ClickStatsService service;

    public ClickStatsController(ClickStatsService service) {
        this.service = service;
    }

    @GetMapping("/api/links/{code}/stats")
    public ClickStatsResponse stats(@PathVariable String code) {
        return ClickStatsResponse.of(service.statsFor(code));
    }
}
