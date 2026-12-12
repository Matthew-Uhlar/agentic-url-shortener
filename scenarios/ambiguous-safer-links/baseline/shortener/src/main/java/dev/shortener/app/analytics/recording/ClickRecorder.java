package dev.shortener.app.analytics.recording;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;

import jakarta.annotation.PostConstruct;
import jakarta.annotation.PreDestroy;

import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.Gauge;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import dev.shortener.app.analytics.store.ClickEventStore;

/**
 * Records clicks without making the redirect wait on the database. {@link #record} only
 * stamps the time, reduces the referrer to its host and offers the click to a bounded
 * in-memory queue (non-blocking by default); a single writer thread inserts queued clicks one
 * by one. Nothing is ever retried:
 * <ul>
 * <li>a full queue drops the click ({@code shortener.clicks.dropped}, {@code reason=queue_full});</li>
 * <li>clicks still queued when the application stops, after a short drain, are dropped
 * ({@code reason=shutdown});</li>
 * <li>a failed insert is logged and counted ({@code shortener.clicks.failed}).</li>
 * </ul>
 * Clicks queued when the process crashes are lost without being counted (documented trade-off).
 */
@Component
public class ClickRecorder {

    /** Writes one click; the production writer is {@link ClickEventStore#insert}. */
    @FunctionalInterface
    interface ClickWriter {
        void write(long linkId, Instant occurredAt, String referrerHost);
    }

    record Click(long linkId, Instant occurredAt, String referrerHost) {
    }

    static final String RECORDED = "shortener.clicks.recorded";
    static final String DROPPED = "shortener.clicks.dropped";
    static final String FAILED = "shortener.clicks.failed";
    static final String QUEUED = "shortener.clicks.queued";

    private static final Logger log = LoggerFactory.getLogger(ClickRecorder.class);
    private static final Duration POLL_INTERVAL = Duration.ofMillis(100);

    private final ClickWriter writer;
    private final Clock clock;
    private final BlockingQueue<Click> queue;
    private final Duration offerTimeout;
    private final Duration shutdownGrace;
    private final AtomicLong unfinished = new AtomicLong();
    private final Counter recorded;
    private final Counter failed;
    private final Counter droppedQueueFull;
    private final Counter droppedShutdown;
    private final Thread writerThread;
    private volatile boolean accepting = true;
    private volatile boolean stopRequested;

    @Autowired
    public ClickRecorder(ClickEventStore store, Clock clock, ObjectProvider<MeterRegistry> meters,
            @Value("${shortener.analytics.queue-capacity:10000}") int queueCapacity,
            @Value("${shortener.analytics.offer-timeout:0ms}") Duration offerTimeout,
            @Value("${shortener.analytics.shutdown-grace:2s}") Duration shutdownGrace) {
        this(store::insert, clock, meters.getIfAvailable(SimpleMeterRegistry::new),
                queueCapacity, offerTimeout, shutdownGrace);
    }

    ClickRecorder(ClickWriter writer, Clock clock, MeterRegistry meters, int queueCapacity,
            Duration offerTimeout, Duration shutdownGrace) {
        if (queueCapacity < 1) {
            throw new IllegalArgumentException("shortener.analytics.queue-capacity must be at least 1");
        }
        this.writer = writer;
        this.clock = clock;
        this.queue = new ArrayBlockingQueue<>(queueCapacity);
        this.offerTimeout = offerTimeout;
        this.shutdownGrace = shutdownGrace;
        this.recorded = Counter.builder(RECORDED).description("Clicks stored").register(meters);
        this.failed = Counter.builder(FAILED).description("Clicks whose insert failed (not retried)")
                .register(meters);
        this.droppedQueueFull = Counter.builder(DROPPED).tag("reason", "queue_full")
                .description("Clicks dropped before storage").register(meters);
        this.droppedShutdown = Counter.builder(DROPPED).tag("reason", "shutdown")
                .description("Clicks dropped before storage").register(meters);
        Gauge.builder(QUEUED, queue, BlockingQueue::size).description("Clicks waiting to be stored")
                .register(meters);
        this.writerThread = Thread.ofPlatform().name("click-writer").daemon().unstarted(this::writeLoop);
    }

    @PostConstruct
    void start() {
        writerThread.start();
    }

    /**
     * Queues one click for {@code linkId} at the current time. Never touches the database and
     * never throws for storage reasons; by default never blocks.
     */
    public void record(long linkId, String refererHeader) {
        Click click = new Click(linkId, clock.instant().truncatedTo(ChronoUnit.MICROS),
                ReferrerHosts.hostOf(refererHeader));
        if (!accepting) {
            droppedShutdown.increment();
            return;
        }
        unfinished.incrementAndGet();
        if (!offer(click)) {
            unfinished.decrementAndGet();
            droppedQueueFull.increment();
            return;
        }
        if (!accepting && queue.remove(click)) {
            // Raced with shutdown after its final drain: count it rather than lose it silently.
            unfinished.decrementAndGet();
            droppedShutdown.increment();
        }
    }

    private boolean offer(Click click) {
        if (offerTimeout.isZero() || offerTimeout.isNegative()) {
            return queue.offer(click);
        }
        try {
            return queue.offer(click, offerTimeout.toNanos(), TimeUnit.NANOSECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return false;
        }
    }

    /**
     * Waits until every accepted click has been written or has failed, for at most
     * {@code timeout}. A test and operations hook; returns whether the recorder became idle.
     */
    public boolean awaitIdle(Duration timeout) throws InterruptedException {
        long deadline = System.nanoTime() + timeout.toNanos();
        while (unfinished.get() > 0) {
            if (System.nanoTime() - deadline >= 0) {
                return false;
            }
            Thread.sleep(5);
        }
        return true;
    }

    private void writeLoop() {
        while (!stopRequested || !queue.isEmpty()) {
            Click click;
            try {
                click = queue.poll(POLL_INTERVAL.toMillis(), TimeUnit.MILLISECONDS);
            } catch (InterruptedException e) {
                return;
            }
            if (click == null) {
                continue;
            }
            try {
                writer.write(click.linkId(), click.occurredAt(), click.referrerHost());
                recorded.increment();
            } catch (RuntimeException e) {
                failed.increment();
                log.warn("Could not record click for link id {} (not retried): {}", click.linkId(), e.toString());
            } finally {
                unfinished.decrementAndGet();
            }
            if (Thread.currentThread().isInterrupted()) {
                return;
            }
        }
    }

    /** Stops accepting clicks, drains for at most the shutdown grace, then counts the rest as dropped. */
    @PreDestroy
    void stop() throws InterruptedException {
        accepting = false;
        stopRequested = true;
        writerThread.join(Math.max(1, shutdownGrace.toMillis()));
        if (writerThread.isAlive()) {
            writerThread.interrupt();
            writerThread.join(500);
        }
        int dropped = 0;
        while (queue.poll() != null) {
            unfinished.decrementAndGet();
            dropped++;
        }
        if (dropped > 0) {
            droppedShutdown.increment(dropped);
            log.warn("Dropped {} queued clicks at shutdown", dropped);
        }
    }
}
