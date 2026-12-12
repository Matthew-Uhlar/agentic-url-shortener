package dev.shortener.app.analytics.stats;

import static org.assertj.core.api.Assertions.assertThat;

import java.time.LocalDate;
import java.time.temporal.ChronoUnit;

import org.junit.jupiter.api.Test;

class ClickStatsServiceTest {

    @Test
    void windowIsTodayAndThe29DaysBefore() {
        LocalDate today = LocalDate.parse("2026-03-30");
        LocalDate first = ClickStatsService.firstDayOfWindow(today);
        assertThat(first).isEqualTo(LocalDate.parse("2026-03-01"));
        assertThat(ChronoUnit.DAYS.between(first, today) + 1).isEqualTo(30);
    }

    @Test
    void windowCrossesMonthAndLeapDay() {
        assertThat(ClickStatsService.firstDayOfWindow(LocalDate.parse("2028-03-01")))
                .isEqualTo(LocalDate.parse("2028-02-01"));
        assertThat(ClickStatsService.firstDayOfWindow(LocalDate.parse("2027-01-15")))
                .isEqualTo(LocalDate.parse("2026-12-17"));
    }
}
