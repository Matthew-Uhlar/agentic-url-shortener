package dev.shortener.app.analytics.stats;

import java.time.Clock;
import java.time.LocalDate;
import java.time.ZoneOffset;

import org.springframework.stereotype.Service;

import dev.shortener.app.analytics.store.ClickEventStore;
import dev.shortener.app.analytics.store.ClickStats;
import dev.shortener.app.link.Link;
import dev.shortener.app.link.LinkService;

/** Per-link click statistics with a 30-day per-day window. */
@Service
public class ClickStatsService {

    /** Days in the per-day window: today (UTC) and the 29 days before it. */
    public static final int WINDOW_DAYS = 30;

    private final LinkService links;
    private final ClickEventStore store;
    private final Clock clock;

    public ClickStatsService(LinkService links, ClickEventStore store, Clock clock) {
        this.links = links;
        this.store = store;
        this.clock = clock;
    }

    /**
     * Returns the statistics for {@code code}.
     *
     * @throws dev.shortener.app.link.LinkNotFoundException if the code is malformed or unknown
     */
    public LinkStats statsFor(String code) {
        Link link = links.get(code);
        LocalDate today = LocalDate.ofInstant(clock.instant(), ZoneOffset.UTC);
        ClickStats stats = store.stats(link.id(), firstDayOfWindow(today), today);
        return new LinkStats(link.code(), stats);
    }

    /** First UTC day of the window that ends with {@code today}. */
    public static LocalDate firstDayOfWindow(LocalDate today) {
        return today.minusDays(WINDOW_DAYS - 1);
    }

    /** A link's code together with its statistics. */
    public record LinkStats(String code, ClickStats stats) {
    }
}
