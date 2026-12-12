package demo;

import java.time.DateTimeException;
import java.time.Instant;
import java.time.LocalDate;
import java.time.LocalTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Set;

record Rules(LocalTime cutoff, String boundary, String host) {
    static final LocalDate SCENARIO_DATE = LocalDate.of(2026, 1, 15);
    private static final DateTimeFormatter CLOCK = DateTimeFormatter.ofPattern("HH:mm:ss", Locale.ROOT);

    static Rules parse(String cutoff, String boundary, String host) {
        if (cutoff == null || !cutoff.matches("[0-9]{2}:[0-9]{2}(:[0-9]{2})?")) {
            throw new IllegalArgumentException("Use HH:mm or HH:mm:ss for the UTC cutoff.");
        }
        LocalTime time;
        try {
            time = LocalTime.parse(cutoff);
        } catch (DateTimeException invalid) {
            throw new IllegalArgumentException("Use a UTC cutoff from 00:00:00 to 23:59:59.");
        }
        if (!"at".equals(boundary) && !"after".equals(boundary)) {
            throw new IllegalArgumentException("Choose at or after for the expiration boundary.");
        }
        if (host == null || !Set.of("docs.example", "support.example").contains(host)) {
            throw new IllegalArgumentException("Choose docs.example or support.example as the destination host.");
        }
        return new Rules(time, boundary, host);
    }

    String clockText() {
        return CLOCK.format(cutoff);
    }

    Instant expiresAt() {
        return cutoff.atDate(SCENARIO_DATE).toInstant(ZoneOffset.UTC);
    }

    List<String> changesSince(Rules previous) {
        var changed = new ArrayList<String>();
        if (previous == null || !cutoff.equals(previous.cutoff)) changed.add("cutoff");
        if (previous == null || !boundary.equals(previous.boundary)) changed.add("boundary");
        if (previous == null || !host.equals(previous.host)) changed.add("host");
        return List.copyOf(changed);
    }
}
