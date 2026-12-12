package dev.shortener.app.analytics.store;

import java.sql.ResultSet;
import java.sql.SQLException;
import java.time.Instant;
import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;

import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Repository;

/** JDBC access to the {@code click_event} table. */
@Repository
public class ClickEventStore {

    /** Upper bound of the {@code referrer_host} column. */
    public static final int MAX_REFERRER_HOST_LENGTH = 255;

    /*
     * One statement, hence one MVCC snapshot: the lifetime total, the last click and the
     * per-day window are computed from the same set of rows even while clicks are inserted
     * concurrently. The outer LEFT JOIN keeps exactly one row when the window is empty.
     */
    private static final String STATS_SQL = """
            WITH clicks AS MATERIALIZED (
                SELECT occurred_at FROM click_event WHERE link_id = :linkId
            ),
            totals AS (
                SELECT count(*) AS total_clicks, max(occurred_at) AS last_click_at FROM clicks
            ),
            days AS (
                SELECT (occurred_at AT TIME ZONE 'UTC')::date AS day, count(*) AS clicks
                FROM clicks
                WHERE occurred_at >= :windowStart AND occurred_at < :windowEnd
                GROUP BY 1
            )
            SELECT t.total_clicks, t.last_click_at, d.day, d.clicks
            FROM totals t LEFT JOIN days d ON true
            ORDER BY d.day
            """;

    private final JdbcClient jdbc;

    public ClickEventStore(JdbcClient jdbc) {
        this.jdbc = jdbc;
    }

    /** Inserts one click; {@code referrerHost} may be null. */
    public void insert(long linkId, Instant occurredAt, String referrerHost) {
        jdbc.sql("INSERT INTO click_event (link_id, occurred_at, referrer_host) VALUES (:linkId, :occurredAt, :host)")
                .param("linkId", linkId)
                .param("occurredAt", OffsetDateTime.ofInstant(occurredAt, ZoneOffset.UTC))
                .param("host", referrerHost)
                .update();
    }

    /**
     * Reads the statistics of one link in a single statement. {@code clicksByDay} covers the
     * UTC days from {@code firstDay} through {@code lastDay}, both inclusive.
     */
    public ClickStats stats(long linkId, LocalDate firstDay, LocalDate lastDay) {
        OffsetDateTime windowStart = firstDay.atStartOfDay().atOffset(ZoneOffset.UTC);
        OffsetDateTime windowEnd = lastDay.plusDays(1).atStartOfDay().atOffset(ZoneOffset.UTC);
        List<Row> rows = jdbc.sql(STATS_SQL)
                .param("linkId", linkId)
                .param("windowStart", windowStart)
                .param("windowEnd", windowEnd)
                .query(ClickEventStore::mapRow)
                .list();
        Row first = rows.getFirst();
        List<ClickStats.DayCount> days = new ArrayList<>();
        for (Row row : rows) {
            if (row.day() != null) {
                days.add(new ClickStats.DayCount(row.day(), row.clicks()));
            }
        }
        return new ClickStats(first.total(), first.last(), days);
    }

    private record Row(long total, Instant last, LocalDate day, long clicks) {
    }

    private static Row mapRow(ResultSet rs, int rowNum) throws SQLException {
        OffsetDateTime last = rs.getObject("last_click_at", OffsetDateTime.class);
        return new Row(
                rs.getLong("total_clicks"),
                last == null ? null : last.toInstant(),
                rs.getObject("day", LocalDate.class),
                rs.getLong("clicks"));
    }
}
