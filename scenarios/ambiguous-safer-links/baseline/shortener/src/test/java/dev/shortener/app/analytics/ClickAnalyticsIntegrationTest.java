package dev.shortener.app.analytics;

import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.content;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.Statement;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

import javax.sql.DataSource;

import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.MeterRegistry;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.MediaType;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.request.MockHttpServletRequestBuilder;

import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

import dev.shortener.app.analytics.recording.ClickRecorder;
import dev.shortener.app.analytics.stats.ClickStatsService;
import dev.shortener.app.analytics.store.ClickEventStore;
import dev.shortener.app.analytics.store.ClickStats;
import dev.shortener.app.web.IntegrationTest;

/**
 * Click recording and statistics against a real PostgreSQL database. Asynchronous writes are
 * awaited with {@link ClickRecorder#awaitIdle} or a bounded poll, never an open-ended sleep.
 */
@IntegrationTest
class ClickAnalyticsIntegrationTest {

    private static final Duration VISIBLE_WITHIN = Duration.ofSeconds(5);
    private static final String PROBLEM_JSON = "application/problem+json";

    @Autowired
    MockMvc mvc;

    @Autowired
    JsonMapper json;

    @Autowired
    JdbcClient jdbc;

    @Autowired
    DataSource dataSource;

    @Autowired
    ClickRecorder recorder;

    @Autowired
    ClickEventStore store;

    @Autowired
    MeterRegistry meters;

    @Autowired
    Clock clock;

    @BeforeEach
    void recorderIsIdle() throws Exception {
        assertThat(recorder.awaitIdle(VISIBLE_WITHIN)).isTrue();
    }

    // ---- counting ------------------------------------------------------------------------

    @Test
    void eachRedirectCountsOnceAndAppearsInStatsWithin5Seconds() throws Exception {
        Created link = create("https://example.com/counted");
        Instant before = Instant.now().truncatedTo(ChronoUnit.MICROS);
        for (int i = 0; i < 3; i++) {
            mvc.perform(get("/" + link.code())).andExpect(status().isFound());
        }

        JsonNode stats = pollStatsUntilTotal(link.code(), 3);
        assertThat(stats.get("code").stringValue()).isEqualTo(link.code());
        Instant last = Instant.parse(stats.get("lastClickAt").stringValue());
        assertThat(stats.get("lastClickAt").stringValue()).endsWith("Z");
        assertThat(last).isBetween(before, Instant.now());
        assertThat(stats.get("clicksByDay")).hasSize(1);
        assertThat(stats.get("clicksByDay").get(0).get("date").stringValue())
                .isEqualTo(LocalDate.ofInstant(last, ZoneOffset.UTC).toString());
        assertThat(stats.get("clicksByDay").get(0).get("clicks").asLong()).isEqualTo(3);

        assertThat(recorder.awaitIdle(VISIBLE_WITHIN)).isTrue();
        assertThat(rowsFor(link.id())).as("no late extra click").isEqualTo(3);
    }

    @Test
    void linkWithoutClicksHasEmptyStats() throws Exception {
        Created link = create("https://example.com/quiet");
        mvc.perform(get("/api/links/" + link.code() + "/stats"))
                .andExpect(status().isOk())
                .andExpect(content().contentTypeCompatibleWith(MediaType.APPLICATION_JSON))
                .andExpect(content().json("{\"code\":\"" + link.code()
                        + "\",\"totalClicks\":0,\"lastClickAt\":null,\"clicksByDay\":[]}",
                        org.springframework.test.json.JsonCompareMode.STRICT));
    }

    @Test
    void statsOfUnknownOrMalformedCodeIs404Problem() throws Exception {
        for (String code : List.of("Zz9Zz9Q", "short", "bad-cod")) {
            mvc.perform(get("/api/links/" + code + "/stats"))
                    .andExpect(status().isNotFound())
                    .andExpect(content().contentTypeCompatibleWith(PROBLEM_JSON))
                    .andExpect(jsonPath("$.status").value(404))
                    .andExpect(jsonPath("$.title").isNotEmpty());
        }
    }

    @Test
    void notFoundRedirectsAndMetadataReadsRecordNoClick() throws Exception {
        Created link = create("https://example.com/metadata");
        long totalBefore = allRows();

        mvc.perform(get("/api/links/" + link.code())).andExpect(status().isOk());
        mvc.perform(get("/api/links/" + link.code() + "/stats")).andExpect(status().isOk());
        mvc.perform(get("/Zz9Zz9Q")).andExpect(status().isNotFound());
        mvc.perform(get("/bad-cod")).andExpect(status().isNotFound());
        mvc.perform(get("/api")).andExpect(status().isNotFound());

        assertThat(recorder.awaitIdle(VISIBLE_WITHIN)).isTrue();
        assertThat(rowsFor(link.id())).isZero();
        assertThat(allRows()).isEqualTo(totalBefore);
    }

    // ---- privacy -------------------------------------------------------------------------

    @Test
    void storesReferrerHostOnly() throws Exception {
        Created link = create("https://example.com/privacy");
        redirect(link, "https://alice:hunter2@News.Example.COM:8443/u/alice/inbox?email=alice%40mail.example#x");
        redirect(link, null);
        redirect(link, "not a url at all");
        redirect(link, "android-app://com.example.app/path");
        assertThat(recorder.awaitIdle(VISIBLE_WITHIN)).isTrue();

        List<String> hosts = jdbc.sql("SELECT referrer_host FROM click_event WHERE link_id = :id ORDER BY id")
                .param("id", link.id()).query(String.class).list();
        assertThat(hosts).containsExactly("news.example.com", null, null, null);

        List<String> columns = jdbc.sql("""
                        SELECT column_name FROM information_schema.columns
                        WHERE table_schema = 'public' AND table_name = 'click_event' ORDER BY column_name""")
                .query(String.class).list();
        assertThat(columns).containsExactly("id", "link_id", "occurred_at", "referrer_host");

        long leaking = jdbc.sql("""
                        SELECT count(*) FROM click_event
                        WHERE referrer_host ~ '[/?#@: ]' OR referrer_host ILIKE '%alice%'""")
                .query(Long.class).single();
        assertThat(leaking).isZero();
    }

    // ---- 30-day window -------------------------------------------------------------------

    @Test
    void windowIncludesDay29AndExcludesDay30ButTotalsAreLifetime() throws Exception {
        for (int attempt = 1; ; attempt++) {
            LocalDate today = LocalDate.ofInstant(clock.instant(), ZoneOffset.UTC);
            Created link = create("https://example.com/window");
            LocalDate day29 = today.minusDays(29);
            LocalDate day30 = today.minusDays(30);
            Instant todayStart = today.atStartOfDay().toInstant(ZoneOffset.UTC);
            insertClick(link.id(), todayStart, "a.example");
            insertClick(link.id(), todayStart.plusMillis(1), null);
            insertClick(link.id(), day29.atStartOfDay().toInstant(ZoneOffset.UTC), null);
            insertClick(link.id(), day30.plusDays(1).atStartOfDay().toInstant(ZoneOffset.UTC).minusNanos(1000), null);
            insertClick(link.id(), today.minusDays(400).atStartOfDay().toInstant(ZoneOffset.UTC), null);

            JsonNode stats = stats(link.code());
            if (!today.equals(LocalDate.ofInstant(clock.instant(), ZoneOffset.UTC)) && attempt == 1) {
                continue; // crossed UTC midnight mid-test; the window moved, so repeat once
            }
            assertThat(stats.get("totalClicks").asLong()).isEqualTo(5);
            assertThat(stats.get("lastClickAt").stringValue()).isEqualTo(todayStart.plusMillis(1).toString());
            assertThat(json.writeValueAsString(stats.get("clicksByDay"))).isEqualTo(
                    "[{\"date\":\"" + day29 + "\",\"clicks\":1},{\"date\":\"" + today + "\",\"clicks\":2}]");
            return;
        }
    }

    @Test
    void storeWindowBoundsAreInclusiveUtcDays() {
        Created link = createQuietly("https://example.com/store-window");
        LocalDate first = LocalDate.parse("2026-01-01");
        LocalDate last = LocalDate.parse("2026-01-30");
        insertClick(link.id(), Instant.parse("2025-12-31T23:59:59.999999Z"), null);
        insertClick(link.id(), Instant.parse("2026-01-01T00:00:00Z"), null);
        insertClick(link.id(), Instant.parse("2026-01-30T23:59:59.999999Z"), null);
        insertClick(link.id(), Instant.parse("2026-01-30T23:59:59.999999Z"), null);
        insertClick(link.id(), Instant.parse("2026-01-31T00:00:00Z"), null);

        ClickStats stats = store.stats(link.id(), first, last);
        assertThat(stats.totalClicks()).isEqualTo(5);
        assertThat(stats.lastClickAt()).isEqualTo(Instant.parse("2026-01-31T00:00:00Z"));
        assertThat(stats.clicksByDay()).containsExactly(
                new ClickStats.DayCount(first, 1), new ClickStats.DayCount(last, 2));
        assertThat(ClickStatsService.firstDayOfWindow(last)).isEqualTo(first);
    }

    // ---- consistency ---------------------------------------------------------------------

    @Test
    void statsAreOneConsistentSnapshotUnderConcurrentInserts() throws Exception {
        Created link = createQuietly("https://example.com/concurrent");
        int batch = 5;
        LocalDate today = LocalDate.ofInstant(clock.instant(), ZoneOffset.UTC);
        Instant base = today.atStartOfDay().toInstant(ZoneOffset.UTC);
        AtomicBoolean stop = new AtomicBoolean();
        ExecutorService pool = Executors.newFixedThreadPool(2);
        try {
            Future<Integer> writer = pool.submit(() -> {
                int batches = 0;
                try (Connection connection = dataSource.getConnection()) {
                    connection.setAutoCommit(false);
                    try (PreparedStatement insert = connection.prepareStatement(
                            "INSERT INTO click_event (link_id, occurred_at, referrer_host) VALUES (?, ?, NULL)")) {
                        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(2);
                        while (!stop.get() && System.nanoTime() < deadline) {
                            for (int i = 0; i < batch; i++) {
                                insert.setLong(1, link.id());
                                insert.setObject(2, OffsetDateTime.ofInstant(
                                        base.plusMillis(batches * batch + i), ZoneOffset.UTC));
                                insert.addBatch();
                            }
                            insert.executeBatch();
                            connection.commit();
                            batches++;
                        }
                    }
                }
                return batches;
            });
            Future<Integer> reader = pool.submit(() -> {
                int reads = 0;
                while (!writer.isDone()) {
                    ClickStats stats = store.stats(link.id(), ClickStatsService.firstDayOfWindow(today), today);
                    long windowed = stats.clicksByDay().stream().mapToLong(ClickStats.DayCount::clicks).sum();
                    assertThat(stats.totalClicks() % batch).as("whole transactions only").isZero();
                    assertThat(windowed).as("window and total from one snapshot").isEqualTo(stats.totalClicks());
                    if (stats.totalClicks() > 0) {
                        long expectedLastMillis = stats.totalClicks() - 1;
                        assertThat(stats.lastClickAt()).isEqualTo(base.plusMillis(expectedLastMillis));
                    } else {
                        assertThat(stats.lastClickAt()).isNull();
                    }
                    reads++;
                }
                return reads;
            });
            int reads = reader.get(30, TimeUnit.SECONDS);
            int batches = writer.get(30, TimeUnit.SECONDS);
            assertThat(batches).isPositive();
            assertThat(reads).isGreaterThan(1);
            assertThat(store.stats(link.id(), ClickStatsService.firstDayOfWindow(today), today).totalClicks())
                    .isEqualTo((long) batches * batch);
        } finally {
            stop.set(true);
            pool.shutdownNow();
            assertThat(pool.awaitTermination(10, TimeUnit.SECONDS)).isTrue();
        }
    }

    // ---- isolation of the redirect from the click store ----------------------------------

    @Test
    void redirectStaysFastWhileClickTableIsExclusivelyLocked() throws Exception {
        Created link = create("https://example.com/locked");
        long worstMs;
        try (Connection locker = dataSource.getConnection()) {
            locker.setAutoCommit(false);
            try (Statement statement = locker.createStatement()) {
                statement.execute("SET LOCAL lock_timeout = '5s'");
                statement.execute("LOCK TABLE click_event IN ACCESS EXCLUSIVE MODE");
            }
            worstMs = 0;
            for (int i = 0; i < 5; i++) {
                long started = System.nanoTime();
                mvc.perform(get("/" + link.code())).andExpect(status().isFound());
                worstMs = Math.max(worstMs, TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started));
            }
            assertThat(recorder.awaitIdle(Duration.ofMillis(300)))
                    .as("the writer is blocked by the lock, the redirects were not").isFalse();
            locker.rollback();
        }
        System.out.printf("redirect latency with ACCESS EXCLUSIVE lock held on click_event: worst %d ms%n", worstMs);
        assertThat(worstMs).as("worst redirect latency under lock (contract allows 3000 ms)").isLessThan(1000);

        assertThat(recorder.awaitIdle(VISIBLE_WITHIN)).isTrue();
        assertThat(rowsFor(link.id())).as("queued clicks written once the lock is released").isEqualTo(5);
    }

    @Test
    void failedInsertsDoNotFailRedirectsAndAreCountedNotRetried() throws Exception {
        Created link = create("https://example.com/failing");
        double failedBefore = failedCount();
        jdbc.sql("ALTER TABLE click_event ADD CONSTRAINT click_event_reject_all CHECK (false) NOT VALID").update();
        try {
            for (int i = 0; i < 3; i++) {
                long started = System.nanoTime();
                mvc.perform(get("/" + link.code())).andExpect(status().isFound());
                assertThat(TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started)).isLessThan(1000);
            }
            assertThat(recorder.awaitIdle(VISIBLE_WITHIN)).isTrue();
            assertThat(failedCount() - failedBefore).as("each attempted insert failed and was counted").isEqualTo(3);
            assertThat(rowsFor(link.id())).isZero();
        } finally {
            jdbc.sql("ALTER TABLE click_event DROP CONSTRAINT IF EXISTS click_event_reject_all").update();
        }

        mvc.perform(get("/" + link.code())).andExpect(status().isFound());
        assertThat(recorder.awaitIdle(VISIBLE_WITHIN)).isTrue();
        assertThat(rowsFor(link.id())).as("only the click after recovery; failed ones not retried").isEqualTo(1);
        assertThat(stats(link.code()).get("totalClicks").asLong()).isEqualTo(1);
    }

    // ---- helpers -------------------------------------------------------------------------

    private record Created(long id, String code) {
    }

    private Created create(String url) throws Exception {
        String body = mvc.perform(post("/api/links").contentType(MediaType.APPLICATION_JSON)
                        .content(json.writeValueAsString(Map.of("url", url))))
                .andExpect(status().isCreated())
                .andReturn().getResponse().getContentAsString();
        String code = json.readTree(body).get("code").stringValue();
        long id = jdbc.sql("SELECT id FROM links WHERE code = :code").param("code", code).query(Long.class).single();
        return new Created(id, code);
    }

    private Created createQuietly(String url) {
        try {
            return create(url);
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    private void redirect(Created link, String referer) throws Exception {
        MockHttpServletRequestBuilder request = get("/" + link.code());
        if (referer != null) {
            request = request.header("Referer", referer);
        }
        mvc.perform(request).andExpect(status().isFound());
    }

    private JsonNode stats(String code) throws Exception {
        String body = mvc.perform(get("/api/links/" + code + "/stats"))
                .andExpect(status().isOk())
                .andReturn().getResponse().getContentAsString();
        return json.readTree(body);
    }

    /** Bounded poll: fails if the expected total is not visible within 5 seconds. */
    private JsonNode pollStatsUntilTotal(String code, long expected) throws Exception {
        long deadline = System.nanoTime() + VISIBLE_WITHIN.toNanos();
        while (true) {
            JsonNode stats = stats(code);
            if (stats.get("totalClicks").asLong() == expected || System.nanoTime() > deadline) {
                assertThat(stats.get("totalClicks").asLong()).as("clicks visible within 5 s").isEqualTo(expected);
                return stats;
            }
            Thread.sleep(20);
        }
    }

    private void insertClick(long linkId, Instant at, String host) {
        jdbc.sql("INSERT INTO click_event (link_id, occurred_at, referrer_host) VALUES (:id, :at, :host)")
                .param("id", linkId)
                .param("at", OffsetDateTime.ofInstant(at, ZoneOffset.UTC))
                .param("host", host)
                .update();
    }

    private long rowsFor(long linkId) {
        return jdbc.sql("SELECT count(*) FROM click_event WHERE link_id = :id")
                .param("id", linkId).query(Long.class).single();
    }

    private long allRows() {
        return jdbc.sql("SELECT count(*) FROM click_event").query(Long.class).single();
    }

    private double failedCount() {
        Counter counter = meters.find("shortener.clicks.failed").counter();
        return counter == null ? 0 : counter.count();
    }
}
