package dev.shortener.workflow;

import java.nio.file.Path;
import java.time.Duration;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Collectors;

/**
 * Settings read from the environment. Reviewer and owner identities come from the
 * operator's configuration, never from a proposal or a fixture.
 *
 * @param home            working directory for run artifacts and the promotion target repository
 * @param verifierRoot    checkout that holds {@code runner/verify-candidate} (Codex's isolated verifier)
 * @param technicalReviewers identities allowed to give the first (technical) approval
 * @param owners          identities allowed to give the second (owner) approval
 * @param lease           how long a runner owns a run before another runner may resume it
 * @param verifierTimeout wall-clock limit for one verifier invocation
 * @param maxBlockedAttempts attempts allowed for a step that reports BLOCKED (infrastructure, not the candidate)
 */
public record WorkflowSettings(Path home, Path verifierRoot, Set<String> technicalReviewers, Set<String> owners,
                               Duration lease, Duration verifierTimeout, int maxBlockedAttempts, boolean demoMode,
                               int parallelism, int runMaxAttempts, Duration runDeadline, String verifierPath) {

    /** The V1 shape, with defaults for the task-graph settings. */
    public WorkflowSettings(Path home, Path verifierRoot, Set<String> technicalReviewers, Set<String> owners,
                            Duration lease, Duration verifierTimeout, int maxBlockedAttempts, boolean demoMode) {
        this(home, verifierRoot, technicalReviewers, owners, lease, verifierTimeout, maxBlockedAttempts, demoMode,
                4, 100, Duration.ofHours(1), "/usr/bin:/bin");
    }

    public static WorkflowSettings fromEnvironment(Map<String, String> env) {
        return from(k -> env.get(k));
    }

    /** Reads settings through a lookup (environment variables, or Spring properties in tests). */
    public static WorkflowSettings from(java.util.function.Function<String, String> lookup) {
        Map<String, String> env = new java.util.HashMap<>();
        for (String k : List.of("WORKFLOW_HOME", "WORKFLOW_VERIFIER_ROOT", "WORKFLOW_TECHNICAL_REVIEWERS", "WORKFLOW_OWNERS",
                "WORKFLOW_LEASE_SECONDS", "WORKFLOW_VERIFIER_TIMEOUT_SECONDS", "WORKFLOW_MAX_BLOCKED_ATTEMPTS", "WORKFLOW_DEMO_MODE",
                "WORKFLOW_PARALLELISM", "WORKFLOW_RUN_MAX_ATTEMPTS", "WORKFLOW_RUN_DEADLINE_SECONDS",
                "WORKFLOW_VERIFIER_PATH")) {
            String v = lookup.apply(k);
            if (v != null && !v.isBlank()) {
                env.put(k, v);
            }
        }
        Path home = Path.of(env.getOrDefault("WORKFLOW_HOME", "workflow-home")).toAbsolutePath().normalize();
        Path verifier = Path.of(env.getOrDefault("WORKFLOW_VERIFIER_ROOT", ".")).toAbsolutePath().normalize();
        return new WorkflowSettings(home, verifier,
                identities(env.getOrDefault("WORKFLOW_TECHNICAL_REVIEWERS", "codex")),
                identities(env.getOrDefault("WORKFLOW_OWNERS", "owner")),
                Duration.ofSeconds(Long.parseLong(env.getOrDefault("WORKFLOW_LEASE_SECONDS", "120"))),
                Duration.ofSeconds(Long.parseLong(env.getOrDefault("WORKFLOW_VERIFIER_TIMEOUT_SECONDS", "300"))),
                Integer.parseInt(env.getOrDefault("WORKFLOW_MAX_BLOCKED_ATTEMPTS", "3")),
                "true".equals(env.get("WORKFLOW_DEMO_MODE")),
                Integer.parseInt(env.getOrDefault("WORKFLOW_PARALLELISM", "4")),
                Integer.parseInt(env.getOrDefault("WORKFLOW_RUN_MAX_ATTEMPTS", "100")),
                Duration.ofSeconds(Long.parseLong(env.getOrDefault("WORKFLOW_RUN_DEADLINE_SECONDS", "3600"))),
                env.getOrDefault("WORKFLOW_VERIFIER_PATH", "/usr/bin:/bin"));
    }

    public WorkflowSettings {
        if (!java.util.Collections.disjoint(technicalReviewers, owners)) {
            throw new IllegalArgumentException("an identity cannot be both technical reviewer and owner");
        }
        if (technicalReviewers.isEmpty() || owners.isEmpty()) {
            throw new IllegalArgumentException("configure at least one technical reviewer and one owner");
        }
        if (maxBlockedAttempts < 1 || maxBlockedAttempts > 10) {
            throw new IllegalArgumentException("WORKFLOW_MAX_BLOCKED_ATTEMPTS must be 1..10");
        }
        if (parallelism < 1 || parallelism > 32) {
            throw new IllegalArgumentException("WORKFLOW_PARALLELISM must be 1..32");
        }
    }

    static Set<String> identities(String csv) {
        return Arrays.stream(csv.split(",")).map(Identity::normalize).filter(s -> !s.isEmpty())
                .collect(Collectors.toUnmodifiableSet());
    }

    /**
     * Environment for trusted verifier and smoke scripts: a fixed PATH, the warm Maven
     * cache's home when WORKFLOW_VERIFIER_HOME names one (else the attempt's own directory),
     * JAVA_HOME, and WORKFLOW_REQUIRE_SANDBOX=1 so candidate code never runs unisolated.
     */
    public Map<String, String> verifierEnv(Path workDir) {
        Map<String, String> env = new java.util.HashMap<>(Map.of("PATH", verifierPath, "LC_ALL", "C",
                "WORKFLOW_REQUIRE_SANDBOX", "1"));
        String home = System.getenv("WORKFLOW_VERIFIER_HOME");
        env.put("HOME", home != null && !home.isBlank() ? home : workDir.toString());
        String javaHome = System.getenv("JAVA_HOME");
        if (javaHome != null) {
            env.put("JAVA_HOME", javaHome);
        }
        String timeout = String.valueOf(Math.max(60, verifierTimeout.toSeconds() - 15));
        env.put("VERIFY_TIMEOUT_SECONDS", timeout);
        return env;
    }

    /**
     * The command for a trusted verifier or smoke entry point (a path relative to the verifier
     * root). With WORKFLOW_TRUSTED_LAUNCHER set (for example {@code sudo -n /usr/local/libexec/workflow-trusted}),
     * the engine stays unprivileged and only that operator-installed launcher runs as root: it
     * accepts the pinned entry points only, from its own root-owned copy of the trust base, with its
     * own environment (tools/trusted-launcher/README.md). Without it the script runs directly as
     * the engine's user (tests and local runs).
     */
    public List<String> trustedCommand(String kind, String entry, List<String> args) {
        String launcher = System.getenv("WORKFLOW_TRUSTED_LAUNCHER");
        List<String> argv = new java.util.ArrayList<>();
        if (launcher != null && !launcher.isBlank()) {
            argv.addAll(Arrays.asList(launcher.trim().split("\\s+")));
            argv.add(kind);
            argv.add(entry);
        } else {
            argv.addAll(List.of("python3", "-I", verifierRoot.resolve(entry).toString()));
        }
        argv.addAll(args);
        return argv;
    }

    public Path runDir(java.util.UUID run) {
        return home.resolve("runs").resolve(run.toString());
    }

    /** The promotion target for a scenario; demo runs never share a repository with normal runs. */
    public Path targetRepo(String scenarioId) {
        return home.resolve("targets").resolve(demoMode ? "demo" : "normal").resolve(scenarioId + ".git");
    }
}
