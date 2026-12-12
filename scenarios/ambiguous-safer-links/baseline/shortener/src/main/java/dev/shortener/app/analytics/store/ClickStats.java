package dev.shortener.app.analytics.store;

import java.time.Instant;
import java.time.LocalDate;
import java.util.List;

/**
 * Click statistics of one link, read from a single database snapshot.
 *
 * @param totalClicks all recorded clicks (lifetime)
 * @param lastClickAt time of the latest click, {@code null} when there is none
 * @param clicksByDay clicks per UTC day inside the requested window, ascending, zero days omitted
 */
public record ClickStats(long totalClicks, Instant lastClickAt, List<DayCount> clicksByDay) {

    public ClickStats {
        clicksByDay = List.copyOf(clicksByDay);
    }

    /** Clicks on one UTC calendar day. */
    public record DayCount(LocalDate date, long clicks) {
    }
}
