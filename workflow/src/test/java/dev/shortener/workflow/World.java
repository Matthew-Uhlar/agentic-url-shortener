package dev.shortener.workflow;

import static org.junit.jupiter.api.Assertions.assertEquals;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * One isolated test world: its own workflow home (and so its own promotion target), a
 * fake verifier root, and the workflow beans wired by hand on the shared database.
 */
final class World {
    static final Path REPO = Path.of("..").toAbsolutePath().normalize();
    static final Path REQUIREMENT = REPO.resolve("scenarios/greenfield-short-code/requirement.txt");
    static final Path CORRECT = REPO.resolve("scenarios/greenfield-short-code/replay/claude-correct.json");
    static final Path WRONG = REPO.resolve("scenarios/greenfield-short-code/replay/claude-wrong-nine.json");

    final Path root;
    final Path home;
    final Path verifierRoot;
    final WorkflowSettings settings;
    final JdbcTemplate jdbc;
    final RunStore store;
    final ApprovalGate gate;
    final TransactionTemplate tx;

    World(JdbcTemplate jdbc, TransactionTemplate tx, Path root, int maxBlocked) throws IOException {
        this(jdbc, tx, root, maxBlocked, Duration.ofSeconds(2), Duration.ofSeconds(60));
    }

    World(JdbcTemplate jdbc, TransactionTemplate tx, Path root, int maxBlocked, Duration lease, Duration verifierTimeout) throws IOException {
        this(jdbc, tx, root, maxBlocked, lease, verifierTimeout, true);
    }

    World(JdbcTemplate jdbc, TransactionTemplate tx, Path root, int maxBlocked, Duration lease, Duration verifierTimeout,
          boolean demoMode) throws IOException {
        this(jdbc, tx, root, maxBlocked, lease, verifierTimeout, demoMode, Set.of("owner"));
    }

    /** A demo world whose configured owners are {@code owners}. */
    World(JdbcTemplate jdbc, TransactionTemplate tx, Path root, Set<String> owners) throws IOException {
        this(jdbc, tx, root, 3, Duration.ofSeconds(2), Duration.ofSeconds(60), true, owners);
    }

    World(JdbcTemplate jdbc, TransactionTemplate tx, Path root, int maxBlocked, Duration lease, Duration verifierTimeout,
          boolean demoMode, Set<String> owners) throws IOException {
        this.root = root;
        this.jdbc = jdbc;
        this.tx = tx;
        this.home = root.resolve("home");
        this.verifierRoot = root.resolve("verifier");
        for (String name : Contracts.runnerFiles(REPO)) {
            if (Contracts.RUNNER.equals(name)) continue;
            Path helper = verifierRoot.resolve(name);
            Files.createDirectories(helper.getParent());
            Files.copy(REPO.resolve(name), helper, StandardCopyOption.REPLACE_EXISTING);
        }
        Path script = verifierRoot.resolve("runner/verify-candidate");
        Files.createDirectories(script.getParent());
        try (var in = World.class.getResourceAsStream("/fake-verifier/runner/verify-candidate")) {
            Files.copy(in, script, StandardCopyOption.REPLACE_EXISTING);
        }
        Path smoke = verifierRoot.resolve(SmokeTask.PINNED_SMOKE);
        Files.createDirectories(smoke.getParent());
        try (var in = World.class.getResourceAsStream("/fake-verifier/" + SmokeTask.PINNED_SMOKE)) {
            Files.copy(in, smoke, StandardCopyOption.REPLACE_EXISTING);
        }
        Files.writeString(smoke.resolveSibling("smoke-profiles.json"), """
                {"core":{"smoke.create":0},"profiles":{"smoke-good":{"":{}},"smoke-first":{"":{}},
                 "smoke-unavailable":{"":{}}}}
                """);
        Path req = verifierRoot.resolve("scenarios/greenfield-short-code/requirement.txt");
        Files.createDirectories(req.getParent());
        Files.copy(REQUIREMENT, req, StandardCopyOption.REPLACE_EXISTING);
        this.settings = new WorkflowSettings(home, verifierRoot, Set.of("codex"), owners,
                lease, verifierTimeout, maxBlocked, demoMode);
        this.store = new RunStore(jdbc, tx, settings);
        this.gate = new ApprovalGate(jdbc, tx, store, settings);
    }

    WorkflowEngine engine() {
        return engine(settings, gate);
    }

    WorkflowEngine engine(WorkflowSettings settings, ApprovalGate gate) {
        return new WorkflowEngine(store, settings, handlers(settings, gate));
    }

    List<TaskHandler> handlers(WorkflowSettings settings, ApprovalGate gate) {
        return List.of(new RequirementsTask(), new BaselineTask(settings), new ClarifyTask(), new DesignTask(), new PlanTask(),
                new ReplayProposalTask(), new LiveProposalTask(), new IntegrateTask(), new VerifyTask(settings, store),
                new SecurityTask(), new ChangeNoteTask(), new ImpactPredictionTask(store), new ImpactCheckTask(settings, store), new ReleaseTask(settings, store), new PromoteTask(settings, gate, jdbc, store),
                new SmokeTask(settings, store));
    }

    RunControl control() {
        return new RunControl(jdbc, tx, store, settings, gate);
    }

    UUID submit(Path fixture, String worker) throws IOException {
        String text = Files.readString(REQUIREMENT);
        return store.create(Scenario.legacy(text, fixture, worker), text, "test");
    }

    UUID submitScenario(Path dir) throws IOException {
        Scenario s = Scenario.load(dir);
        return store.create(s, s.requirementText(), "test");
    }

    RunRecord run(UUID id) {
        return store.find(id).orElseThrow();
    }

    ApprovalGate.Binding binding(UUID id) {
        RunRecord r = run(id);
        return new ApprovalGate.Binding(r.requirementSha256(), r.patchSha256(), r.candidateSha256(), r.evidenceSha256(),
                r.candidateCommit(), r.planRevision());
    }

    ApprovalGate.Result approve(UUID id, ApprovalGate.Role role, String who) {
        return gate.decide(id, role, who, ApprovalGate.Decision.APPROVE, binding(id));
    }

    void verifierSleeps(double seconds) throws IOException {
        Files.writeString(verifierRoot.resolve("sleep"), Double.toString(seconds));
    }

    int verifierInvocations() throws IOException {
        Path log = verifierRoot.resolve("invocations.log");
        return Files.exists(log) ? Files.readAllLines(log).size() : 0;
    }

    int events(UUID id, String kind) {
        return jdbc.queryForObject("select count(*) from workflow_event where run_id = ? and kind = ?", Integer.class, id, kind);
    }

    List<Map<String, Object>> attempts(UUID id) {
        return jdbc.queryForList("select key, attempt, status, recovered, handler, plan_revision from task_attempt where run_id = ?"
                + " order by started_at, key", id);
    }

    int promotions(UUID id) {
        return jdbc.queryForObject("select count(*) from promotion where run_id = ?", Integer.class, id);
    }

    Path target() {
        return settings.targetRepo("greenfield-short-code");
    }

    String targetMain() throws Exception {
        return targetMain("greenfield-short-code");
    }

    String targetMain(String scenario) throws Exception {
        return Git.must(settings.targetRepo(scenario), "rev-parse", "refs/heads/main");
    }

    int attemptsOf(UUID id, String key) {
        return jdbc.queryForObject("select count(*) from task_attempt where run_id = ? and key = ? and status <> 'ABANDONED'",
                Integer.class, id, key);
    }

    void assertEachTaskOnce(UUID id, String... keys) {
        for (String k : keys) {
            assertEquals(1, attemptsOf(id, k), k + " should have exactly one attempt");
        }
    }

    static final String[] PRE_REVIEW = {"requirements", "baseline", "design", "plan", "impl-main", "integrate", "test", "security",
            "docs", "release"};
}
