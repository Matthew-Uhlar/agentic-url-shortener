package dev.shortener.workflow;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Map;

/**
 * The bare promotion target for a scenario. Its first commit is deterministic: an empty
 * tree, the scenario's baseline directory, or another scenario's promoted main.
 */
final class TargetRepo {
    static final String BASELINE_DATE = "2026-01-01T00:00:00Z";
    static final String ZERO = "0000000000000000000000000000000000000000";

    private TargetRepo() {}

    static synchronized Path ensure(WorkflowSettings settings, Scenario s) throws Exception {
        Path target = settings.targetRepo(s.id());
        // Test-only release channel: the isolated recovery exercise first promotes the
        // verified brownfield product, then tries the matching ambiguous upgrade on
        // that exact target. This is never a normal-mode or arbitrary target override.
        if ("enabled".equals(System.getenv("WORKFLOW_RECOVERY_EXERCISE"))) {
            if (!settings.demoMode() || !"enabled".equals(System.getenv("WORKFLOW_TEST_HOOKS"))
                    || !"ambiguous-safer-links".equals(s.id())) {
                throw new IllegalStateException("recovery target is restricted to the isolated ambiguous demo");
            }
            target = settings.targetRepo("brownfield-click-analytics");
            if (!Files.isDirectory(target.resolve("refs"))
                    || Git.run(target, Map.of(), null, "rev-parse", "--verify", "--quiet", "refs/heads/main").exit() != 0) {
                throw new IllegalStateException("recovery exercise requires an existing brownfield target");
            }
        }
        if (!Files.isDirectory(target.resolve("refs"))) {
            Files.createDirectories(target);
            Git.must(target, "init", "--quiet", "--bare", "--initial-branch=main", target.toString());
        }
        if (Git.run(target, Map.of(), null, "rev-parse", "--verify", "--quiet", "refs/heads/main").exit() == 0) {
            return target;
        }
        String from = s.baselineScenario();
        if (from != null) {
            Path other = settings.targetRepo(from);
            Git.Result main = Git.run(other, Map.of(), null, "rev-parse", "--verify", "--quiet", "refs/heads/main");
            if (main.exit() != 0) {
                throw new IllegalStateException("baseline scenario " + from + " has no promoted main yet");
            }
            Git.must(target, "fetch", "--quiet", "--no-tags", other.toString(), "refs/heads/main:refs/baseline/main");
            Git.run(target, Map.of(), null, "update-ref", "refs/heads/main", main.line(), ZERO);
            return target;
        }
        String tree = Git.EMPTY_TREE;
        Path dir = s.baselineDir();
        if (dir != null) {
            Path index = target.resolve("baseline.index");
            Files.deleteIfExists(index);
            Map<String, String> env = Map.of("GIT_INDEX_FILE", index.toString(), "GIT_DIR", target.toString(), "GIT_WORK_TREE", dir.toString());
            Git.must(dir, env, "add", "--all", "--force", ".");
            tree = Git.must(dir, env, "write-tree");
            Files.deleteIfExists(index);
        }
        String commit = Git.run(target, Git.identity("workflow-stage", "stage@workflow.invalid", BASELINE_DATE),
                ("baseline: " + (dir == null ? "empty tree" : "scenario " + s.id()) + "\n").getBytes(StandardCharsets.UTF_8),
                "commit-tree", tree).line();
        // Create-only: never moves main if another process created it first.
        Git.run(target, Map.of(), null, "update-ref", "refs/heads/main", commit, ZERO);
        return target;
    }

    /** Writes the tree of a commit into an empty directory (no .git). */
    static void materialize(Path target, String commit, Path into) throws Exception {
        if (Files.exists(into)) {
            Processes.deleteTree(into);
        }
        Files.createDirectories(into);
        Path index = into.resolveSibling(into.getFileName() + ".index");
        Map<String, String> env = Map.of("GIT_INDEX_FILE", index.toString(), "GIT_DIR", target.toString(), "GIT_WORK_TREE", into.toString());
        Git.must(into, env, "read-tree", commit);
        Git.must(into, env, "checkout-index", "--all", "--force");
        Files.deleteIfExists(index);
    }
}
