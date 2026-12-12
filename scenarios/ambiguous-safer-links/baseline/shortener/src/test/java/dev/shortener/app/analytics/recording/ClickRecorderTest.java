package dev.shortener.app.analytics.recording;

import static org.assertj.core.api.Assertions.assertThat;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

class ClickRecorderTest {

    private static final Instant NOW = Instant.parse("2026-05-04T10:15:30.123456789Z");
    private static final Duration WAIT = Duration.ofSeconds(5);

    private final Clock clock = Clock.fixed(NOW, ZoneOffset.UTC);
    private final MeterRegistry meters = new SimpleMeterRegistry();
    private final List<ClickRecorder.Click> written = new CopyOnWriteArrayList<>();
    private final CountDownLatch release = new CountDownLatch(1);
    private final CountDownLatch writerEntered = new CountDownLatch(1);
    private ClickRecorder recorder;

    @AfterEach
    void stopRecorder() throws InterruptedException {
        release.countDown();
        if (recorder != null) {
            recorder.stop();
        }
    }

    private ClickRecorder start(ClickRecorder.ClickWriter writer, int capacity, Duration grace) {
        recorder = new ClickRecorder(writer, clock, meters, capacity, Duration.ZERO, grace);
        recorder.start();
        return recorder;
    }

    private void collect(long linkId, Instant at, String host) {
        written.add(new ClickRecorder.Click(linkId, at, host));
    }

    /** Writer that blocks on {@link #release} until the test lets it go. */
    private void blockingCollect(long linkId, Instant at, String host) {
        writerEntered.countDown();
        try {
            release.await();
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("interrupted while writing");
        }
        collect(linkId, at, host);
    }

    private double count(String name, String... tags) {
        var counter = meters.find(name).tags(tags).counter();
        return counter == null ? 0 : counter.count();
    }

    @Test
    void writesEachClickOnceWithUtcTimeAndReferrerHostOnly() throws Exception {
        start(this::collect, 100, Duration.ofSeconds(1));
        recorder.record(7, "https://user:pw@Ref.Example.com:8443/secret/path?email=a@b.c");
        recorder.record(7, null);
        recorder.record(8, "garbage");

        assertThat(recorder.awaitIdle(WAIT)).isTrue();
        Instant micros = Instant.parse("2026-05-04T10:15:30.123456Z");
        assertThat(written).containsExactly(
                new ClickRecorder.Click(7, micros, "ref.example.com"),
                new ClickRecorder.Click(7, micros, null),
                new ClickRecorder.Click(8, micros, null));
        assertThat(count(ClickRecorder.RECORDED)).isEqualTo(3);
        assertThat(count(ClickRecorder.FAILED)).isZero();
    }

    @Test
    void fullQueueDropsWithoutBlockingAndCountsTheDrop() throws Exception {
        start(this::blockingCollect, 2, Duration.ofSeconds(1));
        recorder.record(1, null);
        assertThat(writerEntered.await(5, TimeUnit.SECONDS)).isTrue();
        recorder.record(2, null);
        recorder.record(3, null);

        long started = System.nanoTime();
        for (int i = 0; i < 50; i++) {
            recorder.record(4, null);
        }
        long elapsedMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started);

        assertThat(elapsedMs).as("50 offers to a full queue").isLessThan(500);
        assertThat(count(ClickRecorder.DROPPED, "reason", "queue_full")).isEqualTo(50);
        assertThat(recorder.awaitIdle(Duration.ofMillis(50))).as("writer still blocked").isFalse();

        release.countDown();
        assertThat(recorder.awaitIdle(WAIT)).isTrue();
        assertThat(written).extracting(ClickRecorder.Click::linkId).containsExactly(1L, 2L, 3L);
        assertThat(count(ClickRecorder.RECORDED)).isEqualTo(3);
    }

    @Test
    void failedInsertIsCountedAndNotRetried() throws Exception {
        AtomicInteger attempts = new AtomicInteger();
        start((linkId, at, host) -> {
            if (attempts.incrementAndGet() == 1) {
                throw new IllegalStateException("simulated constraint violation");
            }
            collect(linkId, at, host);
        }, 10, Duration.ofSeconds(1));

        recorder.record(1, null);
        assertThat(recorder.awaitIdle(WAIT)).isTrue();
        assertThat(count(ClickRecorder.FAILED)).isEqualTo(1);
        assertThat(written).isEmpty();

        recorder.record(2, null);
        assertThat(recorder.awaitIdle(WAIT)).isTrue();
        assertThat(attempts).hasValue(2);
        assertThat(written).extracting(ClickRecorder.Click::linkId).containsExactly(2L);
        assertThat(count(ClickRecorder.RECORDED)).isEqualTo(1);
    }

    @Test
    void shutdownDrainsWithinGrace() throws Exception {
        start(this::collect, 100, Duration.ofSeconds(2));
        for (int i = 0; i < 20; i++) {
            recorder.record(i, null);
        }
        recorder.stop();
        assertThat(written).hasSize(20);
        assertThat(count(ClickRecorder.DROPPED, "reason", "shutdown")).isZero();
    }

    @Test
    void shutdownCountsClicksItCouldNotDrainAndClicksAfterStop() throws Exception {
        start(this::blockingCollect, 100, Duration.ofMillis(100));
        recorder.record(1, null);
        assertThat(writerEntered.await(5, TimeUnit.SECONDS)).isTrue();
        for (int i = 0; i < 4; i++) {
            recorder.record(2, null);
        }

        recorder.stop();
        assertThat(count(ClickRecorder.DROPPED, "reason", "shutdown")).isEqualTo(4);
        assertThat(count(ClickRecorder.FAILED)).as("the interrupted in-flight write").isEqualTo(1);

        recorder.record(3, null);
        assertThat(count(ClickRecorder.DROPPED, "reason", "shutdown")).isEqualTo(5);
        assertThat(written).isEmpty();
        assertThat(recorder.awaitIdle(Duration.ofMillis(100))).isTrue();
    }

    @Test
    void queueGaugeReportsWaitingClicks() throws Exception {
        start(this::blockingCollect, 10, Duration.ofMillis(100));
        recorder.record(1, null);
        assertThat(writerEntered.await(5, TimeUnit.SECONDS)).isTrue();
        recorder.record(2, null);
        recorder.record(3, null);
        assertThat(meters.find(ClickRecorder.QUEUED).gauge().value()).isEqualTo(2);
    }
}
