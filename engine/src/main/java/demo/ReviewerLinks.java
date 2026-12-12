package demo;

import java.security.SecureRandom;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Objects;
import java.util.PriorityQueue;
import java.util.UUID;

/**
 * Bounded process-local store for the reviewer's own shortened links. The live server and the
 * fixed review suites both create and resolve links through this class.
 */
public final class ReviewerLinks {
    public record Created(String code, String destination, Instant expiresAt) {}
    public record Resolution(int status, String destination) {}
    public record Follow(Resolution redirect, String creator) {}
    public record Details(String code, long clicks, int maxClicks, boolean paused, boolean allowPause) {}

    public static final class CodeTaken extends IllegalArgumentException {
        CodeTaken() { super("That short code is already in use."); }
    }

    // Metadata shares the exact lifetime and capacity bound of its link.
    private static final class Entry {
        final Created link;
        final String creator;
        long clicks;
        int maxClicks;
        boolean allowPause;
        boolean paused;

        Entry(Created link, String creator, int maxClicks, boolean allowPause) {
            this.link = link;
            this.creator = creator;
            this.maxClicks = maxClicks;
            this.allowPause = allowPause && !creator.isEmpty();
        }

        Details details() {
            return new Details(link.code(), clicks, maxClicks, paused, allowPause);
        }

        boolean depleted() {
            return maxClicks != 0 && clicks >= maxClicks;
        }
    }

    /** A destination refused by the URL or host policy, with the policy's specific reason. */
    public static final class Rejected extends IllegalArgumentException {
        private final transient Destinations.Decision decision;

        Rejected(Destinations.Decision decision) {
            super(decision.reason());
            this.decision = decision;
        }

        public Destinations.Decision decision() {
            return decision;
        }
    }

    private static final String ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz";
    private static final int CODE_LENGTH = 8;
    private final SecureRandom random = new SecureRandom();
    private final Clock clock;
    private final Duration ttl;
    private final int capacity;
    private final boolean expireAtDeadline;
    private final LinkedHashMap<String, Entry> links = new LinkedHashMap<>();

    private final PriorityQueue<Created> byExpiry = new PriorityQueue<>(Comparator.comparing(Created::expiresAt));

    public ReviewerLinks() {
        this(Clock.systemUTC(), Duration.ofHours(1), 1024);
    }

    /** Links stop redirecting at their deadline, the live server's behavior. */
    public ReviewerLinks(Clock clock, Duration ttl, int capacity) {
        this(clock, ttl, capacity, true);
    }

    /** With expireAtDeadline false a link still redirects at its deadline and stops just after it. */
    public ReviewerLinks(Clock clock, Duration ttl, int capacity, boolean expireAtDeadline) {
        this.clock = Objects.requireNonNull(clock);
        validatePolicy(ttl, capacity);
        this.ttl = ttl;
        this.capacity = capacity;
        this.expireAtDeadline = expireAtDeadline;
    }

    private static void validatePolicy(Duration ttl, int capacity) {
        Objects.requireNonNull(ttl);
        if (ttl.isZero() || ttl.isNegative()) throw new IllegalArgumentException("TTL must be positive.");
        if (capacity <= 0) throw new IllegalArgumentException("Capacity must be positive.");
    }

    /** The single expiry rule for every stored link. */
    public static boolean expired(Instant now, Instant deadline, boolean expireAtDeadline) {
        int comparison = now.compareTo(deadline);
        return comparison > 0 || (comparison == 0 && expireAtDeadline);
    }

    public Created create(String destination) {
        return create(destination, null);
    }

    /**
     * A null allowedHost permits any DNS host that satisfies the URL policy. The stored and returned
     * destination is the canonical form, validated again before it is stored. An accepted create
     * also evicts every expired link, so an expired code answers 410 until the next accepted
     * create and 404 after it.
     */
    public Created create(String destination, String allowedHost) {
        return create(destination, allowedHost, ttl, capacity);
    }

    /**
     * Apply the current policy to this admission only. All live links count toward
     * capacity, even if created under an earlier policy. Lowering the limit never
     * evicts a live link or changes its original deadline.
     */
    public Created create(String destination, String allowedHost, Duration ttl, int capacity) {
        return create(destination, allowedHost, ttl, capacity, "", 0, false, "");
    }

    /** Creator and feature permissions are supplied by the authenticated gateway. */
    public Created create(String destination, String allowedHost, Duration ttl, int capacity,
                          String creator, int maxClicks, boolean allowPause, String preferredCode) {
        validatePolicy(ttl, capacity);
        if (creator == null || (!creator.isEmpty() && !validCreator(creator))
                || maxClicks < 0 || maxClicks > 100_000 || preferredCode == null
                || (!preferredCode.isEmpty() && (creator.isEmpty() || !preferredCode.matches("[0-9A-Za-z]{8}")))) {
            throw new IllegalArgumentException("Invalid link options.");
        }
        var decision = Destinations.inspect(destination, allowedHost);
        if (!decision.allowed()) throw new Rejected(decision);
        String location = Destinations.canonical(destination);
        decision = Destinations.inspect(location, allowedHost);
        if (!decision.allowed()) throw new Rejected(decision);
        synchronized (this) {
            if (!preferredCode.isEmpty() && links.containsKey(preferredCode)) throw new CodeTaken();
            Instant now = clock.instant();
            // A reduced limit may leave the store over capacity. Check admission
            // before sweeping so a rejected create cannot turn a 410 into a 404.
            if (links.size() > capacity) {
                int live = 0;
                for (Entry entry : links.values()) {
                    if (!expired(now, entry.link.expiresAt(), expireAtDeadline) && ++live >= capacity) {
                        throw new IllegalStateException("The link store is full.");
                    }
                }
            }
            while (!byExpiry.isEmpty() && expired(now, byExpiry.peek().expiresAt(), expireAtDeadline)) {
                links.remove(byExpiry.remove().code());
            }
            if (links.size() >= capacity) throw new IllegalStateException("The link store is full.");
            return store(location, now.plus(ttl), creator, maxClicks, allowPause, preferredCode);
        }
    }

    /** Test hook: stores a destination without validation, as a corrupted store entry would be. */
    public synchronized Created injectUncheckedForTest(String destination) {
        return store(destination, clock.instant().plus(ttl), "", 0, false, "");
    }

    private Created store(String destination, Instant expiresAt, String creator, int maxClicks,
                          boolean allowPause, String preferredCode) {
        String code = preferredCode;
        while (code.isEmpty() || links.containsKey(code)) {
            var chars = new StringBuilder(CODE_LENGTH);
            for (int i = 0; i < CODE_LENGTH; i++) chars.append(ALPHABET.charAt(random.nextInt(ALPHABET.length())));
            code = chars.toString();
        }
        var created = new Created(code, destination, expiresAt);
        links.put(code, new Entry(created, creator, maxClicks, allowPause));
        byExpiry.add(created);
        return created;
    }

    public static boolean validCreator(String actor) {
        if (actor == null || actor.length() != 36) return false;
        try {
            UUID id = UUID.fromString(actor);
            return id.toString().equals(actor) && !id.equals(new UUID(0, 0));
        } catch (IllegalArgumentException invalid) {
            return false;
        }
    }

    /** HEAD and the Tests tools inspect exactly the GET decision without spending a click. */
    public synchronized Resolution resolve(String code) {
        Entry entry = links.get(code);
        if (entry == null) return new Resolution(404, "");
        if (expired(clock.instant(), entry.link.expiresAt(), expireAtDeadline) || entry.depleted())
            return new Resolution(410, "");
        if (entry.paused) return new Resolution(423, "");
        if (!Destinations.isCanonical(entry.link.destination())) return new Resolution(500, "");
        return new Resolution(302, entry.link.destination());
    }

    synchronized boolean clickLimitReached(String code) {
        Entry entry = links.get(code);
        return entry != null && entry.depleted()
                && !expired(clock.instant(), entry.link.expiresAt(), expireAtDeadline);
    }

    /** Only a successful GET consumes a click, atomically with the decision. */
    public synchronized Follow follow(String code) {
        Resolution redirect = resolve(code);
        if (redirect.status() != 302) return new Follow(redirect, "");
        Entry entry = links.get(code);
        entry.clicks++;
        return new Follow(redirect, entry.creator);
    }

    public synchronized Details manage(String actor, String code, boolean pause) {
        Entry entry = links.get(code);
        if (entry == null || !entry.allowPause || !entry.creator.equals(actor)
                || expired(clock.instant(), entry.link.expiresAt(), expireAtDeadline)) return null;
        entry.paused = pause;
        return entry.details();
    }

    public synchronized List<Details> mine(String actor) {
        if (!validCreator(actor)) return List.of();
        var latest = new ArrayList<Details>();
        Instant now = clock.instant();
        for (Entry entry : links.reversed().values()) {
            if (entry.creator.equals(actor) && !expired(now, entry.link.expiresAt(), expireAtDeadline)) {
                latest.add(entry.details());
                if (latest.size() == 20) break;
            }
        }
        return latest;
    }

    public synchronized void resetFeatures() {
        for (Entry entry : links.values()) {
            entry.allowPause = false;
            entry.paused = false;
            entry.maxClicks = 0;
        }
    }

    public synchronized int size() {
        return links.size();
    }
}
