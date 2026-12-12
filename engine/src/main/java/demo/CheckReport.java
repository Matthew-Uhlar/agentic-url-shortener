package demo;

import java.io.PrintStream;
import java.util.Map;

/**
 * Terminal-only run of the reviewer's fixed rule suites, for an reviewer who wants the results
 * without opening a browser. It replays the reviewer guide's "Two-minute rule review" against the
 * same Engine the web page uses, prints every suite and check, and exits 1 if any check fails or a
 * step's executed/reused counts differ from the guide. No network, no files, no credentials.
 *
 *   java -cp reviewer.jar demo.CheckReport
 */
public final class CheckReport {
    private record Step(String title, String cutoff, String boundary, String host, int executed, int reused) {}

    private static final Step[] STEPS = {
        new Step("Run checks with the defaults", "12:00:00", "at", "docs.example", 25, 0),
        new Step("At the exact cutoff: keep redirecting", "12:00:00", "after", "docs.example", 15, 10),
        new Step("Allowed destination: support.example", "12:00:00", "after", "support.example", 18, 7),
        new Step("Run again with no edits", "12:00:00", "after", "support.example", 0, 25),
    };

    /** Plain words beside a bare HTTP status, matching the web page's labels; the number stays. */
    private static final Map<String, String> STATUS_WORDS = Map.of(
        "200", "OK", "201", "created", "302", "redirect", "403", "forbidden",
        "404", "not found", "410", "gone", "422", "rejected", "500", "server error");

    private CheckReport() {}

    static String withWords(String value) {
        if (value.isEmpty()) return "(nothing)";
        String words = STATUS_WORDS.get(value);
        return words == null ? value : value + " " + words;
    }

    public static void main(String[] args) {
        System.exit(run(System.out));
    }

    static int run(PrintStream out) {
        var engine = new Engine();
        boolean ok = true;
        out.println("URL shortener reviewer: fixed rule suites (terminal run, no browser)");
        for (int i = 0; i < STEPS.length; i++) {
            var step = STEPS[i];
            var report = engine.evaluate(step.cutoff(), step.boundary(), step.host());
            var data = report.data();
            int executed = (Integer) data.get("executedChecks");
            int reused = (Integer) data.get("reusedChecks");
            boolean passed = (Boolean) data.get("passed");
            boolean countsMatch = executed == step.executed() && reused == step.reused();
            ok &= passed && countsMatch;
            out.printf("%n%d. %s  (cutoff %s UTC, at cutoff: %s, allowed host: %s)%n", i + 1, step.title(),
                    step.cutoff(), step.boundary().equals("at") ? "410 Gone" : "keep redirecting", step.host());
            out.printf("   executed %d, reused %d (guide expects %d and %d)%s%n", executed, reused,
                    step.executed(), step.reused(), countsMatch ? "" : "  MISMATCH");
            for (var suite : Engine.Suite.values()) {
                var evidence = report.evidence().get(suite);
                boolean fresh = evidence.sourceRun() == report.run();
                out.printf("   %s %s: %d checks, %s%n", evidence.passed() ? "PASS" : "FAIL", suite.label,
                        evidence.checks().size(), fresh ? "executed now" : "reused from run " + evidence.sourceRun());
                for (var check : evidence.checks()) {
                    out.printf("      %s %s%n         %s%n         expected %s, got %s%n", check.passed() ? "ok  " : "FAIL",
                            check.name(), check.url(), withWords(check.expected()), withWords(check.actual()));
                }
            }
        }
        out.printf("%n%s%n", ok ? "PASS every check, and the executed/reused counts match the reviewer guide."
                : "FAIL see the lines marked FAIL or MISMATCH above.");
        return ok ? 0 : 1;
    }
}
