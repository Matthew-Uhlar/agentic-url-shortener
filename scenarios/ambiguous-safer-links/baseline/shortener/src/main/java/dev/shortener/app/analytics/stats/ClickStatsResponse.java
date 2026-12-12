package dev.shortener.app.analytics.stats;

import java.util.List;

import dev.shortener.app.analytics.store.ClickStats;

/**
 * JSON body of {@code GET /api/links/{code}/stats}. {@code lastClickAt} is ISO-8601 UTC or
 * {@code null}; {@code clicksByDay} is ascending and omits days without clicks.
 */
public record ClickStatsResponse(String code, long totalClicks, String lastClickAt, List<Day> clicksByDay) {

    /** Clicks on one UTC day, {@code date} as {@code YYYY-MM-DD}. */
    public record Day(String date, long clicks) {
    }

    static ClickStatsResponse of(ClickStatsService.LinkStats linkStats) {
        ClickStats stats = linkStats.stats();
        return new ClickStatsResponse(
                linkStats.code(),
                stats.totalClicks(),
                stats.lastClickAt() == null ? null : stats.lastClickAt().toString(),
                stats.clicksByDay().stream()
                        .map(day -> new Day(day.date().toString(), day.clicks()))
                        .toList());
    }
}
