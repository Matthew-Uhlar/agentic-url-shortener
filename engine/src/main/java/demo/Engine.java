package demo;

import java.util.ArrayList;
import java.util.Collections;
import java.util.EnumMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.function.Function;

public final class Engine {
    enum Suite {
        REDIRECT("redirect", "Redirect resolution", List.of("cutoff", "boundary"), ReviewSuites::redirect),
        CREATION("creation", "Link creation", List.of("host"), ReviewSuites::creation),
        INTEGRATION("integration", "Create and resolve", List.of("cutoff", "boundary", "host"), ReviewSuites::integration);

        final String id;
        final String label;
        final List<String> inputs;
        final Function<Rules, List<ReviewSuites.Check>> execute;

        Suite(String id, String label, List<String> inputs, Function<Rules, List<ReviewSuites.Check>> execute) {
            this.id = id;
            this.label = label;
            this.inputs = inputs;
            this.execute = execute;
        }
    }

    record Evidence(int sourceRun, int sourceRevision, List<ReviewSuites.Check> checks) {
        Evidence {
            checks = List.copyOf(checks);
        }

        boolean passed() {
            return checks.stream().allMatch(ReviewSuites.Check::passed);
        }
    }

    record Report(int run, int revision, int previousRevision, Rules rules, List<String> changed, Map<Suite, Evidence> evidence) {
        Map<String, Object> data() {
            var suites = new ArrayList<Map<String, Object>>();
            int executed = 0;
            int total = 0;
            boolean passed = true;
            for (var suite : Suite.values()) {
                var result = evidence.get(suite);
                boolean fresh = result.sourceRun() == run;
                var checks = result.checks().stream().map(c -> ordered(
                    "name", c.name(), "url", c.url(), "expected", c.expected(), "actual", c.actual(), "passed", c.passed()
                )).toList();
                suites.add(ordered("id", suite.id, "label", suite.label, "inputs", suite.inputs,
                    "status", fresh ? "executed" : "reused", "sourceRun", result.sourceRun(),
                    "sourceRevision", result.sourceRevision(), "passed", result.passed(),
                    "checkCount", checks.size(), "checks", checks));
                total += checks.size();
                if (fresh) executed += checks.size();
                passed &= result.passed();
            }
            return ordered("run", run, "revision", revision, "previousRevision", previousRevision,
                "changed", changed, "rules", ordered("cutoff", rules.clockText(), "boundary", rules.boundary(), "host", rules.host()),
                "passed", passed, "suites", suites, "totalChecks", total, "executedChecks", executed, "reusedChecks", total - executed);
        }
    }

    /** Keeps report keys in a fixed order so the encoded JSON is stable. */
    private static Map<String, Object> ordered(Object... pairs) {
        var map = new LinkedHashMap<String, Object>();
        for (int i = 0; i < pairs.length; i += 2) map.put((String) pairs[i], pairs[i + 1]);
        return Collections.unmodifiableMap(map);
    }

    private Report latest;

    public Engine() {}

    public synchronized String run(String cutoff, String boundary, String host) {
        return Json.encode(evaluate(cutoff, boundary, host).data());
    }

    synchronized Report evaluate(String cutoff, String boundary, String host) {
        Rules rules = Rules.parse(cutoff, boundary, host);
        int previousRevision = latest == null ? 0 : latest.revision();
        int currentRun = latest == null ? 1 : latest.run() + 1;
        var changes = rules.changesSince(latest == null ? null : latest.rules());
        int revision = changes.isEmpty() ? previousRevision : previousRevision + 1;
        var results = new EnumMap<Suite, Evidence>(Suite.class);
        // Snapshot the previous report. Worker threads only read immutable evidence.
        Report previous = latest;
        // The two independent suites run in parallel on a short-lived pool of two platform threads.
        try (var workers = Executors.newFixedThreadPool(2)) {
            var redirect = workers.submit(() -> assess(Suite.REDIRECT, rules, changes, previous, currentRun, revision));
            var creation = workers.submit(() -> assess(Suite.CREATION, rules, changes, previous, currentRun, revision));
            results.put(Suite.REDIRECT, await(redirect));
            results.put(Suite.CREATION, await(creation));
        }
        // Integration starts after both independent validation branches have joined.
        results.put(Suite.INTEGRATION, assess(Suite.INTEGRATION, rules, changes, previous, currentRun, revision));
        latest = new Report(currentRun, revision, previousRevision, rules, changes, Map.copyOf(results));
        return latest;
    }

    private static Evidence assess(Suite suite, Rules rules, List<String> changes, Report previous, int run, int revision) {
        if (previous != null && Collections.disjoint(suite.inputs, changes)) {
            var cached = previous.evidence().get(suite);
            if (cached.passed()) return cached;
        }
        return new Evidence(run, revision, suite.execute.apply(rules));
    }

    private static Evidence await(Future<Evidence> result) {
        try {
            return result.get();
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("Validation was interrupted.", interrupted);
        } catch (ExecutionException failed) {
            throw new IllegalStateException("Validation failed to complete.", failed.getCause());
        }
    }
}
