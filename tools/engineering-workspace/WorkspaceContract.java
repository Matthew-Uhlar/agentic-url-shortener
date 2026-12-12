package demo;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;

/** Trusted black-box checks for the preview, independent of the patch generator. */
public final class WorkspaceContract {
    private static final String URL = "https://docs.example/help";

    private static void check(boolean value) {
        if (!value) throw new AssertionError();
    }

    public static void main(String[] args) throws Exception {
        var input = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.US_ASCII));
        String[] fields = input.readLine().split(" ");
        var expected = Duration.ofMinutes(Integer.parseInt(fields[0]));
        int capacity = Integer.parseInt(fields[1]);
        check(System.getenv().isEmpty());
        var links = new ReviewerLinks();
        try {
            links.create("http://docs.example/");
            throw new AssertionError();
        } catch (ReviewerLinks.Rejected expectedRejection) {
            check(links.size() == 0);
        }
        check(links.resolve("unknown").equals(new ReviewerLinks.Resolution(404, "")));
        var start = Instant.now();
        var made = links.create("https://DOCS.example:443/help");
        var end = Instant.now();
        check(Duration.between(start, end).abs().compareTo(Duration.ofSeconds(1)) < 0);
        check(!made.expiresAt().isBefore(start.plus(expected)) && !made.expiresAt().isAfter(end.plus(expected)));
        check(!ReviewerLinks.expired(made.expiresAt().minusNanos(1), made.expiresAt(), true));
        check(ReviewerLinks.expired(made.expiresAt(), made.expiresAt(), true));
        check(links.resolve(made.code()).equals(new ReviewerLinks.Resolution(302, URL)));
        for (int i = 1; i < capacity; i++) links.create(URL);
        check(links.size() == capacity);
        try {
            links.create(URL);
            throw new AssertionError();
        } catch (IllegalStateException full) {
            check(links.size() == capacity);
            check(links.resolve(made.code()).equals(new ReviewerLinks.Resolution(302, URL)));
        }
        // Keep the non-default constructor and its deterministic clock usable.
        var fixed = new ReviewerLinks(Clock.fixed(Instant.EPOCH, ZoneOffset.UTC), Duration.ofSeconds(3), 2);
        check(fixed.create(URL).expiresAt().equals(Instant.EPOCH.plusSeconds(3)));
        var corrupt = fixed.injectUncheckedForTest("http://docs.example/");
        check(fixed.resolve(corrupt.code()).equals(new ReviewerLinks.Resolution(500, "")));
        // This fixed contract is independent of the provider's suggested cases.
        var actor = "6f1ca2d4-0000-4000-8000-e488457ce142";
        var guest = "2646d6ab-0000-4000-8000-e488457ce143";
        var controls = new ReviewerLinks();
        var managed = controls.create(URL, null, expected, 2, actor, 2, true, "docs1001");
        check(managed.code().equals("docs1001"));
        check(controls.manage(guest, managed.code(), true) == null);
        check(controls.manage(actor, managed.code(), true).paused());
        check(controls.follow(managed.code()).redirect().equals(new ReviewerLinks.Resolution(423, "")));
        check(!controls.manage(actor, managed.code(), false).paused());
        check(controls.follow(managed.code()).redirect().status() == 302);
        check(controls.follow(managed.code()).redirect().status() == 302);
        check(controls.follow(managed.code()).redirect().equals(new ReviewerLinks.Resolution(410, "")));
        controls.resetFeatures();
        check(controls.resolve(managed.code()).status() == 302);
        System.out.println("ok " + expected.toMinutes() + " " + capacity);
    }
}
