package dev.shortener.workflow;

import static dev.shortener.workflow.ApprovalGate.Role.OWNER;
import static dev.shortener.workflow.ApprovalGate.Role.TECHNICAL;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assertions.assertThrows;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.dao.DataAccessException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * The task graph: parallel implementation with a join, selective re-planning, fallback,
 * safe stop and budgets, clarification, smoke-triggered and manual rollback, base binding
 * and metrics. Uses a two-task scenario built in a temporary directory.
 */
@SpringBootTest
@EnabledIfEnvironmentVariable(named = "WORKFLOW_DB_URL", matches = ".+")
class TaskGraphTest {
    static final String CODE = "src/main/java/demo/ShortCode.java";
    static final String NAMES = "src/main/java/demo/ShortCodeNames.java";

    @Autowired JdbcTemplate jdbc;
    @Autowired TransactionTemplate tx;
    @TempDir Path tmp;

    /** A scenario with two independent implementation tasks (two files). */
    Path twoTaskScenario(String id, boolean live, String clarification) throws Exception {
        Path dir = tmp.resolve("scenarios").resolve(id);
        Path replay = dir.resolve("replay");
        Files.createDirectories(replay.resolve("tasks"));
        Files.copy(World.REQUIREMENT, dir.resolve("requirement.txt"));
        Files.writeString(replay.resolve("plan.json"), """
                {"tasks": [{"id": "code", "stage": "implementation", "dependsOn": [], "targetPaths": ["%s"]},
                           {"id": "names", "stage": "implementation", "dependsOn": [], "targetPaths": ["%s"]}]}
                """.formatted(CODE, NAMES));
        Files.copy(World.CORRECT, replay.resolve("tasks/code.json"));
        Files.writeString(replay.resolve("tasks/names.json"), namesFixture("public static final String NAME = \"short\";"));
        String clar = clarification == null ? "null" : clarification;
        String proposal = clarification == null ? "{\"replay\": \"replay\", \"live\": " + live + "}"
                : "{\"replayByAnswer\": {\"eight\": \"replay\", \"ten\": \"replay-ten\"}}";
        if (clarification != null) {
            Path ten = dir.resolve("replay-ten");
            Files.createDirectories(ten.resolve("tasks"));
            Files.copy(replay.resolve("plan.json"), ten.resolve("plan.json"));
            Files.copy(replay.resolve("tasks/code.json"), ten.resolve("tasks/code.json"));
            Files.writeString(ten.resolve("tasks/names.json"), namesFixture("public static final String NAME = \"ten\";"));
        }
        Files.writeString(dir.resolve("scenario.json"), """
                {"schema": 1, "id": "%s", "kind": "greenfield", "requirement": "requirement.txt", "worker": "claude",
                 "baseline": null, "targetPaths": ["%s", "%s"], "proposal": %s,
                 "verifier": "runner/verify-candidate", "clarification": %s}
                """.formatted(id, CODE, NAMES, proposal, clar));
        return dir;
    }

    static String namesFixture(String line) throws Exception {
        String diff = "diff --git a/" + NAMES + " b/" + NAMES + "\nnew file mode 100644\n--- /dev/null\n+++ b/" + NAMES
                + "\n@@ -0,0 +1,4 @@\n+package demo;\n+\n+public final class ShortCodeNames {\n+    " + line + " }\n";
        return RunStore.JSON.writeValueAsString(Map.of("fixture", "greenfield-short-code-v1", "model", "hand-written",
                "provenance", "test fixture", "candidateDiff", diff));
    }

    static WorkflowSettings with(World w, int maxAttempts, int runMaxAttempts) {
        return with(w, maxAttempts, runMaxAttempts, 4);
    }

    static WorkflowSettings with(World w, int maxAttempts, int runMaxAttempts, int parallelism) {
        WorkflowSettings s = w.settings;
        return new WorkflowSettings(s.home(), s.verifierRoot(), s.technicalReviewers(), s.owners(), s.lease(), s.verifierTimeout(),
                maxAttempts, true, parallelism, runMaxAttempts, Duration.ofHours(1), "/usr/bin:/bin");
    }

    UUID toReview(World w, Path scenario) throws Exception {
        UUID id = w.submitScenario(scenario);
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id), () -> String.valueOf(w.run(id).failureReason()));
        return id;
    }

    void approveBoth(World w, UUID id) {
        assertTrue(w.approve(id, TECHNICAL, "codex").accepted());
        assertTrue(w.approve(id, OWNER, "owner").accepted());
    }

    @org.junit.jupiter.params.ParameterizedTest
    @org.junit.jupiter.params.provider.ValueSource(ints = {1, 4})
    void twoIndependentTasksRunInParallelAndJoinIntoOneVerifiedRelease(int workers) throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        WorkflowSettings settings = with(w, 3, 100, workers);
        // STARTED includes queue time. Count concurrent handler calls and use one worker as the control.
        CountDownLatch entered = new CountDownLatch(2);
        AtomicInteger active = new AtomicInteger(), peak = new AtomicInteger();
        AtomicInteger completed = new AtomicInteger(), completedAtJoin = new AtomicInteger();
        var handlers = new ArrayList<>(w.handlers(settings, w.gate));
        handlers.removeIf(h -> h instanceof ReplayProposalTask || h instanceof IntegrateTask);
        handlers.add(new ReplayProposalTask() {
            @Override public TaskOutcome run(TaskContext ctx) throws Exception {
                peak.accumulateAndGet(active.incrementAndGet(), Math::max);
                try {
                    entered.countDown();
                    // With one worker the first call times out, returns and releases the second.
                    entered.await(workers == 1 ? 500 : 5000, TimeUnit.MILLISECONDS);
                    return super.run(ctx);
                } finally {
                    active.decrementAndGet();
                    completed.incrementAndGet();
                }
            }
        });
        handlers.add(new IntegrateTask() {
            @Override public TaskOutcome run(TaskContext ctx) throws Exception {
                completedAtJoin.set(completed.get());
                return super.run(ctx);
            }
        });
        WorkflowEngine engine = new WorkflowEngine(w.store, settings, handlers);
        UUID id = w.submitScenario(twoTaskScenario("parallel", false, null));
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, engine.drive(id), () -> String.valueOf(w.run(id).failureReason()));

        assertEquals(Math.min(workers, 2), peak.get(), "actual concurrent proposal handlers");
        assertEquals(2, completedAtJoin.get(), "both proposals completed before integration");
        w.assertEachTaskOnce(id, "impl-code", "impl-names", "integrate", "release");

        // The join saw both, the verifier admitted both files, release committed exactly those two.
        assertEquals(1, w.verifierInvocations());
        assertEquals(2, w.store.output(id, "integrate").path("parts").size());
        assertEquals(Set.of(CODE, NAMES), Set.copyOf(RunStore.JSON.convertValue(w.store.output(id, "release").path("admittedFiles"),
                Map.class).keySet()));
        approveBoth(w, id);
        assertEquals(State.PROMOTED, engine.drive(id));
        assertEquals(TaskRecord.Status.SUCCEEDED, w.store.task(id, "smoke").status());
        assertEquals(w.run(id).candidateCommit(), w.targetMain("parallel"));
    }

    @Test
    void liveWithoutACommandFallsBackToReplayAtOnce() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        UUID id = toReview(w, twoTaskScenario("fallback", true, null));
        TaskRecord t = w.store.task(id, "impl-code");
        assertTrue(t.usingFallback());
        assertEquals(List.of("live-proposal", "replay-proposal"), jdbc.queryForList(
                "select handler from task_attempt where run_id = ? and key = 'impl-code' order by attempt", String.class, id));
        assertEquals(2, w.events(id, "TASK_FALLBACK"));
        assertEquals("replay", w.store.output(id, "impl-code").path("source").asText());
    }

    @org.junit.jupiter.params.ParameterizedTest
    @org.junit.jupiter.params.provider.ValueSource(booleans = {false, true})
    void supersededSourceKeepsHistoryAndCannotPromoteOrResume(boolean approved) throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        // Disposable test keys. No operator exchange or actual reviewer is involved.
        var generator = java.security.KeyPairGenerator.getInstance("Ed25519");
        var technical = generator.generateKeyPair();
        var owner = generator.generateKeyPair();
        Path dir = twoTaskScenario("signed-source", false, null);
        Path replay = dir.resolve("replay");
        String briefSha = Digests.sha256(Files.writeString(replay.resolve("brief.json"), "{}"));
        Path planFile = replay.resolve("plan.json");
        var plan = (com.fasterxml.jackson.databind.node.ObjectNode) RunStore.JSON.readTree(Files.readAllBytes(planFile));
        plan.put("briefSha256", briefSha);
        for (var task : plan.path("tasks")) {
            Path fixture = replay.resolve("tasks").resolve(task.path("id").asText() + ".json");
            ((com.fasterxml.jackson.databind.node.ObjectNode) task).put("sha256", Digests.sha256(fixture));
        }
        String planSha = Digests.sha256(Files.writeString(planFile, plan.toString()));
        Path spec = dir.resolve("scenario.json");
        var scenario = RunStore.JSON.readTree(Files.readAllBytes(spec));
        ((com.fasterxml.jackson.databind.node.ObjectNode) scenario.path("proposal"))
                .put("generated", true).put("origin", "operator-model").put("briefSha256", briefSha).put("planSha256", planSha)
                .put("technicalKey", SourceReviewTest.publicHex(technical)).put("ownerKey", SourceReviewTest.publicHex(owner));
        Files.writeString(spec, scenario.toString());
        UUID id = toReview(w, dir);
        var before = w.binding(id);
        String next = "e".repeat(64);
        assertFalse(w.control().supersede(id, before, next).accepted());
        String proof = signedDecision(w.run(id), technical, "TECHNICAL", "codex");
        assertTrue(w.gate.decide(id, TECHNICAL, "codex", ApprovalGate.Decision.APPROVE, before, proof).accepted());
        if (approved) {
            assertTrue(w.gate.decide(id, OWNER, "owner", ApprovalGate.Decision.APPROVE, before,
                    signedDecision(w.run(id), owner, "OWNER", "owner")).accepted());
        }
        assertFalse(w.control().supersede(id, before, "invalid").accepted());
        var result = w.control().supersede(id, before, next);
        assertTrue(result.accepted(), result.reason());
        assertEquals(State.STOPPED, w.run(id).state());
        assertEquals(2, w.run(id).planRevision());
        assertNull(w.run(id).evidenceSha256());
        assertEquals(approved ? 2 : 1, w.store.approvals(id).size());
        assertEquals(1, w.events(id, "SOURCE_SUPERSEDED"));
        assertFalse(w.control().resume(id, "owner", "cannot renew this scope").accepted());
        assertFalse(w.control().replan(id, "owner", null, null, "old scope").accepted());
        assertFalse(w.control().supersede(id, before, next).accepted());
        assertFalse(w.gate.decide(id, TECHNICAL, "codex", ApprovalGate.Decision.APPROVE, before, proof).accepted());
        assertEquals(State.STOPPED, w.engine().drive(id));
        assertTrue(w.store.promotion(id).isEmpty());
    }

    private static String signedDecision(RunRecord run, java.security.KeyPair key, String role, String actor) throws Exception {
        var signer = java.security.Signature.getInstance("Ed25519");
        signer.initSign(key.getPrivate());
        signer.update(SourceReview.message(run, role, actor, "APPROVE").getBytes(java.nio.charset.StandardCharsets.UTF_8));
        return java.util.Base64.getEncoder().encodeToString(signer.sign());
    }

    @Test
    void replanningOneTaskKeepsTheIndependentOneAndMakesOldApprovalsStale() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        Path scenario = twoTaskScenario("replan", false, null);
        UUID id = toReview(w, scenario);
        ApprovalGate.Binding before = w.binding(id);
        assertTrue(w.approve(id, TECHNICAL, "codex").accepted());
        String oldCommit = w.run(id).candidateCommit();

        Path changed = tmp.resolve("names-v2.json");
        Files.writeString(changed, namesFixture("public static final String NAME = \"v2\";"));
        RunControl.Result r = w.control().replan(id, "owner", "impl-names", changed, "rename");
        assertTrue(r.accepted(), r.reason());
        assertEquals(2, w.run(id).planRevision());
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));

        assertEquals(1, w.attemptsOf(id, "impl-code"), "the independent task was not run again");
        assertEquals(2, w.attemptsOf(id, "impl-names"), "the changed task re-ran");
        assertEquals(2, w.attemptsOf(id, "test"), "everything downstream of the change re-ran");
        assertEquals(1, w.attemptsOf(id, "requirements"));
        assertTrue(w.events(id, "TASK_INVALIDATED") > 0);
        assertNotEquals(oldCommit, w.run(id).candidateCommit());

        // The approval given for revision 1 is not carried over, and replaying it is refused as stale.
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.run(id).state());
        WorkflowFlowTest.assertRefused(w.gate.decide(id, TECHNICAL, "codex", ApprovalGate.Decision.APPROVE, before), "stale");
        approveBoth(w, id);
        assertEquals(State.PROMOTED, w.engine().drive(id));
        assertEquals(1, jdbc.queryForObject("select count(*) from approval where run_id = ? and plan_revision = 1", Integer.class, id));
        assertEquals(2, jdbc.queryForObject("select count(*) from approval where run_id = ? and plan_revision = 2", Integer.class, id));
    }

    @Test
    void replanWithoutAnyChangeReusesEveryPureResult() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        UUID id = toReview(w, twoTaskScenario("noop", false, null));
        String commit = w.run(id).candidateCommit();
        assertTrue(w.control().replan(id, "owner", null, null, "no-op").accepted());
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));
        assertEquals(1, w.verifierInvocations(), "the verifier result was reused, not re-run");
        String tree = Git.must(w.settings.targetRepo("noop"), "rev-parse", commit + "^{tree}");
        assertEquals(tree, Git.must(w.settings.targetRepo("noop"), "rev-parse", w.run(id).candidateCommit() + "^{tree}"),
                "the release content is identical; only the revision in the commit message differs");
        assertEquals(2, w.attemptsOf(id, "release"), "release is bound to the revision and re-ran");
        assertTrue(w.events(id, "TASK_REUSED") >= 1);
    }

    @Test
    void clarificationWaitsForAPersonAndAChangedAnswerReplans() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        var before = w.store.metrics();
        UUID id = w.submitScenario(twoTaskScenario("ambiguous", false,
                "{\"question\": \"Eight or ten?\", \"answers\": [\"eight\", \"ten\"]}"));
        assertEquals(State.AWAITING_CLARIFICATION, w.engine().drive(id), () -> w.run(id).failureReason());
        assertFalse(w.control().clarify(id, "claude", "eight").accepted(), "the worker cannot answer");
        assertFalse(w.control().clarify(id, "owner", "nine").accepted(), "only offered answers");
        assertTrue(w.control().clarify(id, "owner", "eight").accepted());
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));
        assertEquals("eight", w.store.output(id, "design").path("answer").asText());
        var after = w.store.metrics();
        assertEquals(before.get("retries"), after.get("retries"), "answering a question is not a retry");
        for (String k : List.of("clarification_waits", "repeated_attempts")) {
            assertEquals((Long) before.get(k) + 1, after.get(k), k);
        }

        RunControl.Result r = w.control().clarify(id, "owner", "ten");
        assertTrue(r.accepted(), r.reason());
        assertEquals(2, w.run(id).planRevision());
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));
        assertEquals("ten", w.store.output(id, "design").path("answer").asText());
        assertEquals(1, w.attemptsOf(id, "requirements"), "work before the question is kept");
        assertEquals(2, w.attemptsOf(id, "impl-names"));
        assertTrue(w.store.output(id, "docs").isObject());
    }

    @Test
    void safeStopFinishesRunningWorkThenResumeContinues() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        UUID id = w.submitScenario(twoTaskScenario("stop", false, null));
        assertTrue(w.control().stop(id, "owner", "maintenance window").accepted());
        assertEquals(State.STOPPED, w.engine().drive(id));
        assertEquals(0, jdbc.queryForObject("select count(*) from task_attempt where run_id = ?", Integer.class, id));
        assertEquals(State.STOPPED, w.engine().drive(id), "a stopped run is not picked up");
        assertTrue(w.control().resume(id, "owner", "maintenance complete").accepted());
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));
    }

    @Test
    void resumeRequiresASettledStopAnAuthorizedDemoOwnerAndAReason() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        UUID id = w.submitScenario(twoTaskScenario("pause", false,
                "{\"question\": \"Eight or ten?\", \"answers\": [\"eight\", \"ten\"]}"));
        RunControl control = w.control();
        assertEquals(State.AWAITING_CLARIFICATION, w.engine().drive(id));
        assertTrue(control.clarify(id, "owner", "eight").accepted());
        var budget = w.run(id).budgetFrom();
        assertTrue(control.stop(id, "owner", "maintenance").accepted());
        for (State expected : List.of(State.EXECUTING, State.STOPPED)) {
            assertEquals(expected, w.run(id).state());
            if (expected == State.EXECUTING) {
                assertFalse(control.resume(id, "owner", "too early").accepted());
            }
            assertFalse(control.replan(id, "owner", null, null, "new plan").accepted());
            assertFalse(control.clarify(id, "owner", "ten").accepted());
            assertTrue(w.run(id).stopRequested());
            assertEquals("eight", w.run(id).clarification());
            assertEquals(State.STOPPED, w.engine().drive(id));
        }
        assertFalse(control.resume(id, "codex", "retry").accepted());
        assertFalse(control.resume(id, "stranger", "retry").accepted());
        assertFalse(control.resume(id, "owner", "  ").accepted());
        assertFalse(control.resume(id, "owner", null).accepted());
        assertEquals(5, w.events(id, "RESUME_REFUSED"));
        assertEquals(budget, w.run(id).budgetFrom());
        assertEquals(1, w.run(id).planRevision());
        assertTrue(control.resume(id, "owner", "maintenance complete").accepted());
        var renewed = w.run(id).budgetFrom();
        assertTrue(renewed.isAfter(budget));
        assertFalse(control.resume(id, "owner", "duplicate").accepted());
        assertTrue(control.replan(id, "owner", null, null, "new plan").accepted());
        assertEquals(renewed, w.run(id).budgetFrom(), "a re-plan does not grant more attempts");
        assertEquals(1, w.events(id, "RESUMED"));
        assertTrue(w.store.approvals(id).isEmpty());
    }

    @Test
    void normalResumeUsesTheSubmittingOsAccountAndPreservesApprovalGates() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("normal"), 3, Duration.ofSeconds(2), Duration.ofSeconds(60), false);
        UUID id = w.submit(World.CORRECT, "claude");
        assertTrue(w.control().stop(id, "operator", "maintenance").accepted());
        assertEquals(State.STOPPED, w.engine().drive(id));
        World demo = new World(jdbc, tx, tmp.resolve("demo"), 3);
        assertFalse(demo.control().resume(id, "owner", "different mode").accepted());
        assertFalse(w.control().resume(id, "owner", "typed identity").accepted());
        assertTrue(w.control().resume(id, null, "maintenance complete").accepted());
        assertEquals("local-" + Identity.localOperator(id), jdbc.queryForObject(
                "select actor from workflow_event where run_id = ? and kind = 'RESUMED'", String.class, id));
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));
        assertFalse(w.approve(id, TECHNICAL, "codex").accepted());
        assertTrue(w.store.approvals(id).isEmpty());
    }

    @Test
    void missingOrDifferentSubmittingAccountCannotBeReplacedByALaterClaim() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        for (String account : List.of("", "different-account")) {
            UUID id = UUID.randomUUID();
            jdbc.update("insert into workflow_run (id, scenario, requirement_text, requirement_sha256, fixture_path,"
                    + " worker, demo_mode) values (?, 'legacy', 'text', ?, 'test', 'claude', true)", id, RunStore.sha("text"));
            w.store.event(id, "test", "RUN_CREATED", null, State.RECEIVED,
                    account.isEmpty() ? Map.of() : Map.of("operator", account));
            jdbc.update("update workflow_run set state = 'EXECUTING', stop_requested = true where id = ?", id);
            jdbc.update("update workflow_run set state = 'STOPPED' where id = ?", id);
            w.store.event(id, "test", "RUN_CREATED", null, State.RECEIVED, Map.of("operator", Identity.localOperator(id)));
            assertFalse(w.control().resume(id, "owner", "new account").accepted());
            assertEquals(State.STOPPED, w.run(id).state());
        }
    }

    /** A run whose release succeeded while a stop was pending: STOPPED, release done, not in review. */
    UUID heldAtRelease(World w, String scenario) throws Exception {
        Files.createDirectories(w.home);
        Files.writeString(w.home.resolve("slow-release"), "2");
        UUID id = w.submitScenario(twoTaskScenario(scenario, false, null));
        var driving = java.util.concurrent.Executors.newSingleThreadExecutor().submit(() -> w.engine().drive(id));
        long deadline = System.nanoTime() + 30_000_000_000L;
        while (w.store.tasks(id).stream().noneMatch(t -> t.key().equals("release") && t.status() == TaskRecord.Status.RUNNING)) {
            assertTrue(System.nanoTime() < deadline, "release started");
            Thread.sleep(20);
        }
        assertTrue(w.control().stop(id, "owner", "hold the release").accepted());
        assertEquals(State.STOPPED, driving.get(), "the stop is honoured before review");
        Files.delete(w.home.resolve("slow-release"));
        return id;
    }

    @Test
    void theLegalReviewEdgeRefusesFabricatedOrMismatchedPrerequisites() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        UUID id = heldAtRelease(w, "fabricated");
        assertTrue(w.control().resume(id, "owner", "release hold lifted").accepted());
        assertEquals(State.EXECUTING, w.run(id).state());
        var release = w.store.output(id, "release");
        String sha = "a".repeat(64);
        String review = "update workflow_run set state = 'AWAITING_TECHNICAL_REVIEW', patch_sha256 = ?, candidate_sha256 = ?,"
                + " evidence_sha256 = ?, base_commit = ?, candidate_commit = ? where id = ?";
        // The legal EXECUTING -> review edge with digests the release did not produce.
        assertThrows(DataAccessException.class, () -> jdbc.update(review, release.path("patchSha256").asText(),
                sha, release.path("evidenceSha256").asText(), release.path("baseCommit").asText(),
                release.path("candidateCommit").asText(), id), "candidate digest differs from the release");
        assertThrows(DataAccessException.class, () -> jdbc.update(review, release.path("patchSha256").asText(),
                release.path("candidateSha256").asText(), sha, release.path("baseCommit").asText(),
                release.path("candidateCommit").asText(), id), "evidence digest differs from the release");
        // Fabricated attempts: a result in one statement, a gap in numbering, another handler.
        assertThrows(DataAccessException.class, () -> jdbc.update("insert into task_attempt (run_id, key, attempt, plan_revision,"
                + " handler, input_sha256, status, output, output_sha256) values (?, 'release', 2, 1, 'release', ?, 'SUCCEEDED',"
                + " '{}'::jsonb, ?)", id, sha, sha));
        assertThrows(DataAccessException.class, () -> jdbc.update("insert into task_attempt (run_id, key, attempt, plan_revision,"
                + " handler, input_sha256, status) values (?, 'test', 9, 1, 'verify', ?, 'STARTED')", id, sha));
        assertThrows(DataAccessException.class, () -> jdbc.update("insert into task_attempt (run_id, key, attempt, plan_revision,"
                + " handler, input_sha256, status) values (?, 'test', 2, 1, 'release', ?, 'STARTED')", id, sha));
        // A task result must equal a succeeded attempt's output exactly, from the task's own handler.
        assertThrows(DataAccessException.class, () -> jdbc.update("update task set output = jsonb_set(output, '{target}', '\"/x\"')"
                + " where run_id = ? and key = 'release'", id));
        // The approver allow-list is the migrations' alone.
        assertThrows(DataAccessException.class, () -> jdbc.update("insert into authorized_approver (approver, role) values ('codex', 'OWNER')"));
        assertEquals(State.EXECUTING, w.run(id).state());
        // The engine's own entry, with the release's digests, is accepted.
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));
    }

    @Test
    void aCachedVerificationFromThePreviousValidatorCannotProduceAFreshRelease() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        Path source = twoTaskScenario("cached-policy", false, null);
        UUID id = toReview(w, source);
        var verified = (com.fasterxml.jackson.databind.node.ObjectNode) w.store.output(id, "test").deepCopy();
        String entry = verified.get("verifier").textValue();
        // Before #55 the legacy runner's key was the hash of the entry point map alone.
        String historical = Digests.sha256(RunStore.json(Map.of(entry, Digests.sha256(w.verifierRoot.resolve(entry))))
                .getBytes(java.nio.charset.StandardCharsets.UTF_8));
        assertNotEquals(historical, verified.get("verifierPolicySha256").textValue());
        var release = new ReleaseTask(w.settings, w.store);
        var ctx = new TaskContext(w.run(id), Scenario.load(source), w.store.task(id, "release"), 2, false,
                w.home.resolve("runs/cached-policy-check"), Map.of("test", verified, "baseline", w.store.output(id, "baseline")),
                Map.of(), "");
        verified.put("verifierPolicySha256", historical);
        assertTrue(release.run(ctx) instanceof TaskOutcome.Rejected r && r.reason().contains("policy changed"));
        verified.remove("verifierPolicySha256");
        assertTrue(release.run(ctx) instanceof TaskOutcome.Rejected r && r.reason().contains("no bound policy"));
        assertFalse(Files.exists(ctx.workDir()), "neither stale result created a release worktree");
    }

    @org.junit.jupiter.params.ParameterizedTest
    @org.junit.jupiter.params.provider.ValueSource(strings = {"runner/verify-candidate", "runner/candidate_oracle.py",
            "runner/isolation/Compile.java"})
    void aVerifierChangedAfterVerificationIsNotReleased(String changedFile) throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        Files.createDirectories(w.home);
        Files.writeString(w.home.resolve("slow-release"), "2");
        UUID id = w.submitScenario(twoTaskScenario("policy-drift", false, null));
        var driving = java.util.concurrent.Executors.newSingleThreadExecutor().submit(() -> w.engine().drive(id));
        long deadline = System.nanoTime() + 30_000_000_000L;
        while (w.store.tasks(id).stream().noneMatch(t -> t.key().equals("release") && t.status() == TaskRecord.Status.RUNNING)) {
            assertTrue(System.nanoTime() < deadline, "release started");
            Thread.sleep(20);
        }
        assertTrue(w.store.output(id, "test").path("verifierPolicySha256").isTextual(), "the verdict records its policy");
        Path verifier = w.verifierRoot.resolve(changedFile);
        Files.writeString(verifier, Files.readString(verifier) + "\n# changed after the verdict\n");
        driving.get();
        Files.delete(w.home.resolve("slow-release"));
        assertTrue(w.store.task(id, "release").status() != TaskRecord.Status.SUCCEEDED, "no release under another policy");
        String reasons = String.join(" | ", jdbc.queryForList(
                "select coalesce(reason, '') from task_attempt where run_id = ? and key = 'release'", String.class, id));
        assertTrue(reasons.contains("verifier policy changed"), reasons);
        assertTrue(w.run(id).state() != State.AWAITING_TECHNICAL_REVIEW, "nothing reaches review");
    }

    @Test
    void stopAcceptedWhileReleaseRunsHoldsReviewUntilResume() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        Files.createDirectories(w.home);
        Files.writeString(w.home.resolve("slow-release"), "2");
        UUID id = w.submitScenario(twoTaskScenario("stop-release", false, null));
        var driving = java.util.concurrent.Executors.newSingleThreadExecutor().submit(() -> w.engine().drive(id));
        long deadline = System.nanoTime() + 30_000_000_000L;
        while (w.store.tasks(id).stream().noneMatch(t -> t.key().equals("release") && t.status() == TaskRecord.Status.RUNNING)) {
            assertTrue(System.nanoTime() < deadline, "release started");
            Thread.sleep(20);
        }
        assertTrue(w.control().stop(id, "owner", "hold the release").accepted());
        assertEquals(State.STOPPED, driving.get(), "the stop is honoured before review");
        assertEquals(TaskRecord.Status.SUCCEEDED, w.store.task(id, "release").status(), "running work finished and was recorded");
        assertEquals(0, w.events(id, "RELEASE_READY"));
        assertEquals(1, w.events(id, "REVIEW_HELD_BY_STOP"));
        assertFalse(w.approve(id, TECHNICAL, "codex").accepted(), "no approval while stopped");
        Files.delete(w.home.resolve("slow-release"));
        assertTrue(w.control().resume(id, "owner", "release hold lifted").accepted());
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));
        assertEquals(1, w.attemptsOf(id, "release"), "resume reuses the finished release");
        approveBoth(w, id);
        assertEquals(State.PROMOTED, w.engine().drive(id));
    }

    @Test
    void twoApprovedRunsCannotReserveOneTargetTogether() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        Path scenario = twoTaskScenario("shared-target", false, null);
        UUID first = toReview(w, scenario);
        UUID second = toReview(w, scenario);
        approveBoth(w, first);
        approveBoth(w, second);
        String target = w.store.output(first, "release").path("target").asText();
        assertTrue(w.store.claim(first, "first-owner", Duration.ofMinutes(1)));
        assertNotNull(w.store.begin(first, "promote", "first-owner", 100));
        assertFalse(w.control().replan(first, "owner", null, null, "new revision").accepted());
        assertEquals(State.APPROVED, w.engine().drive(second));
        assertEquals(0, w.attemptsOf(second, "promote"));
        w.store.release(first, "first-owner");
        assertEquals(State.PROMOTED, w.engine().drive(first));
        assertTrue(w.store.claim(second, "next-owner", Duration.ofMinutes(1)));
        assertFalse(w.store.reserveTarget(target, second, "wrong-token"));
        assertFalse(w.store.reserveTarget(target + "/other", second, "next-owner"));
        assertTrue(w.store.reserveTarget(target, second, "next-owner"));
    }

    @Test
    @EnabledIfEnvironmentVariable(named = "WORKFLOW_DB_RUNTIME_ROLE", matches = ".+")
    void runtimeCannotInsertOrTakeOverReservationsDirectly() throws Exception {
        assertEquals(System.getenv("WORKFLOW_DB_RUNTIME_ROLE"), jdbc.queryForObject("select current_user", String.class));
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        Path scenario = twoTaskScenario("db-reservation", false, null);
        UUID first = toReview(w, scenario);
        UUID second = toReview(w, scenario);
        approveBoth(w, first);
        approveBoth(w, second);
        String target = w.store.output(first, "release").path("target").asText();
        assertTrue(w.store.claim(first, "first-owner", Duration.ofMinutes(1)));
        assertTrue(w.store.claim(second, "second-owner", Duration.ofMinutes(1)));
        assertNotNull(w.store.begin(first, "promote", "first-owner", 100));
        var directUpdate = assertThrows(DataAccessException.class, () -> jdbc.update(
                "update target_reservation set run_id = ? where target = ?", second, target));
        assertEquals("42501", ((java.sql.SQLException) directUpdate.getMostSpecificCause()).getSQLState());
        var directInsert = assertThrows(DataAccessException.class, () -> jdbc.update(
                "insert into target_reservation(target, run_id) values (?, ?)", target + "/unbound", second));
        assertEquals("42501", ((java.sql.SQLException) directInsert.getMostSpecificCause()).getSQLState());
        assertFalse(w.store.reserveTarget(target, second, "second-owner"));
        assertFalse(w.store.reserveTarget(target + "/unbound", second, "second-owner"));
        assertEquals(first, jdbc.queryForObject("select run_id from target_reservation where target = ?", UUID.class, target));
    }

    @Test
    void replanBeforeBeginLeavesTargetAvailable() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        Path scenario = twoTaskScenario("replan-target", false, null);
        UUID first = toReview(w, scenario);
        UUID second = toReview(w, scenario);
        approveBoth(w, first);
        approveBoth(w, second);
        assertTrue(w.store.claim(first, "stale-owner", Duration.ofMinutes(1)));
        assertTrue(w.control().replan(first, "owner", null, null, "before begin").accepted());
        assertNull(w.store.begin(first, "promote", "stale-owner", 100));
        assertEquals(0, jdbc.queryForObject("select count(*) from target_reservation where run_id = ?", Integer.class, first));
        assertEquals(State.PROMOTED, w.engine().drive(second));
    }

    @Test
    void staleDisplayedPromotionCannotReserveTargetAfterFreshApproval() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        UUID id = toReview(w, twoTaskScenario("bound-promotion", false, null));
        approveBoth(w, id);
        ApprovalGate.Binding old = w.binding(id);
        assertTrue(w.control().replan(id, "owner", null, null, "new scope").accepted());
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));
        approveBoth(w, id);
        assertEquals(old.planRevision() + 1, w.run(id).planRevision());

        String lease = "bound-promotion-lease";
        assertTrue(w.store.claim(id, lease, Duration.ofMinutes(1)));
        assertThrows(RunStore.PromotionRefusedException.class, () -> w.store.begin(id, "promote", lease, 100, old));
        assertEquals(0, w.attemptsOf(id, "promote"));
        assertEquals(0, jdbc.queryForObject("select count(*) from target_reservation where run_id = ?", Integer.class, id));
        Path target = Path.of(w.store.output(id, "release").path("target").asText());
        assertEquals(w.run(id).baseCommit(), Git.must(target, "rev-parse", PromoteTask.TARGET_REF));

        assertNotNull(w.store.begin(id, "promote", lease, 100, w.binding(id)));
        assertFalse(w.control().replan(id, "owner", null, null, "during promotion").accepted());
        w.store.release(id, lease);
        assertEquals(State.PROMOTED, w.engine().drive(id, w.binding(id)));
    }

    @Test
    void readProjectionRemainsOnOneRevisionWhenAnotherConnectionCommitsAReplan() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        UUID id = toReview(w, twoTaskScenario("trace-snapshot", false, null));
        approveBoth(w, id);
        int revision = w.run(id).planRevision();
        try (var writer = java.util.concurrent.Executors.newSingleThreadExecutor()) {
            w.store.readSnapshot(() -> {
                assertEquals(State.APPROVED, w.run(id).state());
                int eventsBefore = w.store.events(id).size();
                try {
                    assertTrue(writer.submit(() -> w.control().replan(id, "owner", null, null, "new scope").accepted())
                            .get(10, java.util.concurrent.TimeUnit.SECONDS));
                } catch (Exception e) {
                    throw new AssertionError("concurrent replan must commit while a reader holds a snapshot", e);
                }
                assertEquals(revision, w.run(id).planRevision());
                assertEquals(eventsBefore, w.store.events(id).size());
                assertEquals(2, w.store.approvals(id).size());
                return null;
            });
        }
        assertEquals(revision + 1, w.run(id).planRevision());
        assertEquals(State.EXECUTING, w.run(id).state());
    }

    @Test
    void restoreCrashFollowedByAnotherTipRecordsOneHistoricalRollback() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        UUID id = toReview(w, twoTaskScenario("restore-history", false, null));
        approveBoth(w, id);
        String lease = "test-owner";
        assertTrue(w.store.claim(id, lease, Duration.ofMinutes(1)));
        var promote = w.store.begin(id, "promote", lease, 100);
        RunRecord run = w.run(id);
        var release = w.store.output(id, "release");
        var ctx = new TaskContext(run, run.spec(), w.store.task(id, "promote"), promote.attempt(), false,
                tmp.resolve("promote"), Map.of("release", release), Map.of(), lease);
        w.store.finish(id, promote, lease, new PromoteTask(w.settings, w.gate, jdbc, w.store).run(ctx));
        assertNotNull(w.store.begin(id, "smoke", lease, 100));
        Path target = Path.of(release.path("target").asText());
        var op = new TargetOperation(target, run, TargetOperation.Kind.RESTORE, run.candidateCommit(), run.baseCommit());
        assertThrows(IllegalStateException.class, () -> w.store.fencedRefMove(id, lease, () -> {
            op.apply();
            throw new IllegalStateException("SQL rollback after Git restore");
        }, "TARGET_REF_RESTORED", State.PROMOTED, Map.of()));
        Git.must(target, "update-ref", PromoteTask.TARGET_REF, run.candidateCommit(), run.baseCommit());
        w.store.release(id, lease);
        assertEquals(State.ROLLED_BACK, w.engine().drive(id));
        assertEquals(State.ROLLED_BACK, w.engine().drive(id));
        assertEquals(run.candidateCommit(), Git.must(target, "rev-parse", PromoteTask.TARGET_REF));
        assertEquals(1, w.store.rollbacks(id).size());
        assertEquals(1, w.events(id, "TARGET_REF_RESTORED"));
        assertEquals(1, w.events(id, "TARGET_MOVED_AFTER_RESTORE"));
        assertEquals(1, w.events(id, "RESTORED_SERVICE_UNCONFIRMED"));
    }

    @Test
    void gitOperationSurvivesLossOfItsSqlReceiptAndALaterMove() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        UUID id = toReview(w, twoTaskScenario("operation-recovery", false, null));
        approveBoth(w, id);
        RunRecord run = w.run(id);
        Path target = Path.of(w.store.output(id, "release").path("target").asText());
        TargetOperation op = new TargetOperation(target, run, TargetOperation.Kind.PROMOTE,
                run.baseCommit(), run.candidateCommit());
        assertTrue(w.store.claim(id, "test-owner", Duration.ofMinutes(1)));
        assertThrows(IllegalStateException.class, () -> w.store.fencedRefMove(id, "test-owner", () -> {
            op.apply();
            throw new IllegalStateException("simulated loss after Git committed");
        }, "TARGET_REF_UPDATED", run.state(), Map.of()));
        assertTrue(op.applied());
        assertFalse(w.store.recordedRefMove(id, "TARGET_REF_UPDATED", run.candidateCommit()));
        Git.must(target, "update-ref", PromoteTask.TARGET_REF, run.baseCommit(), run.candidateCommit());
        op.apply();
        assertEquals(run.baseCommit(), Git.must(target, "rev-parse", PromoteTask.TARGET_REF));
    }

    /** The scenario with the pinned smoke script named. */
    Path withSmoke(Path scenario) throws Exception {
        Path file = scenario.resolve("scenario.json");
        Files.writeString(file, Files.readString(file).replaceFirst("\\{", "{\"smoke\": \"" + SmokeTask.PINNED_SMOKE + "\", "));
        return scenario;
    }

    @Test
    void unavailableSmokeIsInconclusiveAndNeverMovesMain() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        UUID id = toReview(w, withSmoke(twoTaskScenario("smoke-unavailable", false, null)));
        UUID other = toReview(w, tmp.resolve("scenarios/smoke-unavailable"));
        approveBoth(w, id);
        approveBoth(w, other);
        Files.writeString(w.verifierRoot.resolve("smoke-exit"), "2");
        assertEquals(State.PROMOTED, w.engine().drive(id));
        assertEquals(w.run(id).candidateCommit(), w.targetMain("smoke-unavailable"), "an infrastructure error never restores");
        assertEquals(0, w.events(id, "TARGET_REF_RESTORED"));
        assertEquals(1, w.events(id, "SMOKE_INCONCLUSIVE"));
        assertTrue(w.store.claim(other, "other-owner", Duration.ofMinutes(1)));
        assertFalse(w.store.reserveTarget(w.store.output(id, "release").path("target").asText(), other, "other-owner"));
        assertEquals(3, w.attemptsOf(id, "smoke"), "retried as blocked first");
        assertEquals(0, jdbc.queryForObject("select count(*) from rollback where run_id = ?", Integer.class, id));
    }

    @Test
    void failedSmokeOnAFirstReleaseRestoresTheBaseAndSaysThereWasNoPriorService() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        UUID id = toReview(w, withSmoke(twoTaskScenario("smoke-first", false, null)));
        String base = w.run(id).baseCommit();
        approveBoth(w, id);
        assertNull(w.store.lastKnownGood(w.store.output(id, "release").path("target").asText(), id));
        Files.writeString(w.verifierRoot.resolve("smoke-exit"), "1");
        assertEquals(State.ROLLED_BACK, w.engine().drive(id));
        assertEquals(base, w.targetMain("smoke-first"));
        assertEquals("none", jdbc.queryForObject("select detail ->> 'priorService' from workflow_event where run_id = ?"
                + " and kind = 'TARGET_REF_RESTORED'", String.class, id));
    }

    @org.junit.jupiter.params.ParameterizedTest
    @org.junit.jupiter.params.provider.CsvSource({"1, FAILED", "2, UNAVAILABLE"})
    void inconclusiveRestoredServiceHoldsTargetAcrossRestart(int exit, String verdict) throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        Path scenario = withSmoke(twoTaskScenario("smoke-first", false, null));
        UUID id = toReview(w, scenario);
        UUID next = toReview(w, scenario);
        approveBoth(w, id);
        approveBoth(w, next);
        String target = w.store.output(id, "release").path("target").asText();
        RunRecord run = w.run(id);
        // Substitute only the prior release lookup. Its check runs against the actual restored Git tree.
        RunStore history = org.mockito.Mockito.spy(w.store);
        org.mockito.Mockito.doReturn(new RunStore.GoodRelease(run.baseCommit(), "smoke-good", null,
                SmokeTask.PINNED_SMOKE)).when(history).goodRelease(target, id);
        var handlers = new java.util.ArrayList<>(w.handlers(w.settings, w.gate));
        handlers.removeIf(handler -> handler.kind().equals("smoke"));
        handlers.add(new SmokeTask(w.settings, history));
        Files.writeString(w.verifierRoot.resolve("smoke-exit"), "1");
        Files.writeString(w.verifierRoot.resolve("restored-smoke-exit"), String.valueOf(exit));
        assertEquals(State.ROLLED_BACK, new WorkflowEngine(w.store, w.settings, handlers).drive(id));
        assertEquals(verdict, jdbc.queryForObject("select output ->> 'restoredSmoke' from task_attempt"
                + " where run_id = ? and key = 'smoke' and status = 'FAILED'", String.class, id));
        assertEquals(TaskRecord.Status.FAILED, w.store.task(id, "smoke").status());
        assertEquals(verdict, w.store.output(id, "smoke").path("restoredSmoke").asText());
        assertEquals(jdbc.queryForObject("select output_sha256 from task_attempt"
                + " where run_id = ? and key = 'smoke' and status = 'FAILED'", String.class, id),
                w.store.task(id, "smoke").outputSha256());
        assertTrue(w.store.claim(next, "next-owner", Duration.ofMinutes(1)));
        assertFalse(new RunStore(jdbc, tx, w.settings).reserveTarget(target, next, "next-owner"));
        assertEquals(State.ROLLED_BACK, w.engine().drive(id));
        assertEquals(run.baseCommit(), Git.must(Path.of(target), "rev-parse", PromoteTask.TARGET_REF));
        assertEquals(1, w.events(id, "TARGET_REF_RESTORED"));
    }

    @Test
    void aPassedSmokeMakesThePromotionTheLastKnownGood() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        UUID id = toReview(w, withSmoke(twoTaskScenario("smoke-good", false, null)));
        approveBoth(w, id);
        assertEquals(State.PROMOTED, w.engine().drive(id));
        String target = w.store.output(id, "release").path("target").asText();
        assertEquals(w.run(id).candidateCommit(), w.store.lastKnownGood(target, UUID.randomUUID()));
        assertNull(w.store.lastKnownGood(target, id), "a run is never its own last-known-good");
    }

    @Test
    void aPartForAnotherClarificationAnswerIsRejected() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        Path scenario = twoTaskScenario("wrong-answer", false, "{\"question\": \"Eight or ten?\", \"answers\": [\"eight\", \"ten\"]}");
        Path names = scenario.resolve("replay/tasks/names.json");
        Files.writeString(names, Files.readString(names).replaceFirst("\\{", "{\"answer\": \"ten\", "));
        UUID id = w.submitScenario(scenario);
        assertEquals(State.AWAITING_CLARIFICATION, w.engine().drive(id));
        assertTrue(w.control().clarify(id, "owner", "eight").accepted());
        assertEquals(State.REJECTED, w.engine().drive(id));
        assertTrue(w.run(id).failureReason().contains("clarification answer ten"), w.run(id).failureReason());
    }

    @Test
    void attemptBudgetStopsTheRunSafely() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        WorkflowSettings four = with(w, 3, 4);
        WorkflowEngine engine = w.engine(four, w.gate);
        RunControl control = new RunControl(jdbc, tx, w.store, four, w.gate);
        UUID id = w.submitScenario(twoTaskScenario("budget", false, null));
        assertEquals(State.STOPPED, engine.drive(id));
        assertTrue(w.run(id).failureReason().contains("budget"));
        RunRecord stopped = w.run(id);
        assertTrue(control.resume(id, "owner", "allow four more attempts").accepted());
        var detail = RunStore.readTree(jdbc.queryForObject(
                "select detail::text from workflow_event where run_id = ? and kind = 'RESUMED'", String.class, id));
        assertEquals("allow four more attempts", detail.path("reason").asText());
        assertEquals(stopped.stopReason(), detail.path("stopReason").asText());
        assertEquals(stopped.budgetFrom().toString(), detail.path("previousBudgetFrom").asText());
        assertEquals(w.run(id).budgetFrom().toString(), detail.path("budgetFrom").asText());
        assertEquals(4, detail.path("attemptsUsed").asInt());
        assertEquals(4, detail.path("attemptLimit").asInt());
        assertEquals(3600, detail.path("deadlineSeconds").asInt());
        assertEquals(0, w.store.attemptsInBudget(w.run(id)));
        assertNull(w.run(id).failureReason());
        assertEquals(State.STOPPED, engine.drive(id), "the fresh budget is again 4 attempts");
        assertTrue(w.control().resume(id, "owner", "finish with the standard attempt limit").accepted());
        assertEquals(2, w.events(id, "RESUMED"));
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id), "a runner with a larger budget finishes it");
    }

    @Test
    void failedSmokeCheckRollsBackAutomatically() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        UUID id = toReview(w, twoTaskScenario("smoke", false, null));
        String base = w.run(id).baseCommit();
        approveBoth(w, id);
        Files.createDirectories(w.home);
        Files.writeString(w.home.resolve("force-smoke-failure"), "test");
        assertEquals(State.ROLLED_BACK, w.engine().drive(id));
        assertEquals(base, w.targetMain("smoke"), "main is back where it was");
        assertEquals(1, w.events(id, "TARGET_REF_UPDATED"));
        assertEquals(1, w.events(id, "TARGET_REF_RESTORED"));
        Map<String, Object> rb = jdbc.queryForMap("select cause, from_commit, to_commit from rollback where run_id = ?", id);
        assertEquals("SMOKE_FAILED", rb.get("cause"));
        assertEquals(base, rb.get("to_commit"));
        assertNotNull(jdbc.queryForObject("select rolled_back_at from promotion where run_id = ?", Object.class, id));
        Map<String, Object> m = w.store.metrics();
        assertTrue(((Number) m.get("rollbacks")).intValue() >= 1);
        assertNotNull(m.get("mttr_seconds"));
    }

    @Test
    void manualRollbackIsDisabledUntilItIsFencedAndReceipted() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        UUID id = toReview(w, twoTaskScenario("manual", false, null));
        approveBoth(w, id);
        assertEquals(State.PROMOTED, w.engine().drive(id));
        RunControl.Result r = w.control().rollback(id, "owner", "product decision");
        assertFalse(r.accepted());
        assertTrue(r.reason().contains("disabled"), r.reason());
        assertEquals(State.PROMOTED, w.run(id).state());
        assertEquals(w.run(id).candidateCommit(), w.targetMain("manual"), "main was not moved");
    }

    static void moveMain(Path target) throws Exception {
        String main = Git.must(target, "rev-parse", "refs/heads/main");
        String next = Git.run(target, Git.identity("someone", "someone@example.invalid", "2026-02-01T00:00:00Z"),
                "another change\n".getBytes(), "commit-tree", main + "^{tree}", "-p", main).line();
        Git.must(target, "update-ref", "refs/heads/main", next, main);
    }

    @Test
    void targetMovedWhileVerifyingIsRefusedAtReleaseAndAReplanVerifiesTheNewBase() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        UUID id = w.submitScenario(twoTaskScenario("moving", false, null));
        w.verifierSleeps(2);
        var pool = java.util.concurrent.Executors.newSingleThreadExecutor();
        var driving = pool.submit(() -> w.engine().drive(id));
        long deadline = System.currentTimeMillis() + 20_000;
        while (w.verifierInvocations() == 0 && System.currentTimeMillis() < deadline) {
            Thread.sleep(50);
        }
        String bound = w.store.output(id, "baseline").path("baseCommit").asText();
        moveMain(w.settings.targetRepo("moving"));
        assertEquals(State.REJECTED, driving.get());
        pool.shutdown();
        assertTrue(w.run(id).failureReason().contains("stale"), w.run(id).failureReason());
        assertEquals(0, w.attemptsOf(id, "promote"));

        Files.delete(w.verifierRoot.resolve("sleep"));
        assertTrue(w.control().replan(id, "owner", null, null, "target moved").accepted());
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));
        String rebound = w.store.output(id, "baseline").path("baseCommit").asText();
        assertNotEquals(bound, rebound);
        assertEquals(rebound, w.run(id).baseCommit(), "release committed on the base the verifier judged");
        assertEquals(2, w.verifierInvocations(), "the new base was verified again");
        approveBoth(w, id);
        assertEquals(State.PROMOTED, w.engine().drive(id));
    }

    @Test
    void metricsHaveUnitsAndDenominators() throws Exception {
        World w = new World(jdbc, tx, tmp.resolve("w"), 3);
        UUID id = toReview(w, twoTaskScenario("metrics", false, null));
        approveBoth(w, id);
        assertEquals(State.PROMOTED, w.engine().drive(id));
        Map<String, Object> m = w.store.metrics();
        for (String k : List.of("finished_runs", "promoted_runs", "success_rate", "task_runs", "retries", "retries_per_task_run",
                "rollbacks", "promotions", "rollbacks_per_promotion", "mttr_seconds", "mean_end_to_end_seconds",
                "median_end_to_end_seconds")) {
            assertTrue(m.containsKey(k), k);
        }
        assertTrue(((Number) m.get("promotions")).intValue() >= 1);
        assertTrue(((Number) m.get("latency_samples")).intValue() >= 1);
    }

    @Test
    void policyRefusesTrustBaseAndUnnamedBuildFiles() {
        List<String> allowed = List.of("src/main/java/a/A.java", "pom.xml");
        assertEquals(null, Policy.refusal("src/main/java/a/A.java", allowed));
        assertEquals(null, Policy.refusal("pom.xml", allowed));
        assertNotNull(Policy.refusal("build.gradle", allowed));
        assertNotNull(Policy.refusal(".github/workflows/x.yml", List.of(".github/workflows/x.yml")));
        assertNotNull(Policy.refusal("runner/verify-candidate", List.of("runner/verify-candidate")));
        assertNotNull(Policy.refusal("src/../runner/x", allowed));
        assertNotNull(Policy.refusal("src/main/resources/META-INF/services/x", List.of("src/main/resources/META-INF/services/x")));
        assertNotNull(Policy.refusal("src/.hidden/A.java", List.of("src/.hidden/A.java")));
        assertNotNull(TaskGraph.planRefusal(List.of(Map.of("id", "a", "targetPaths", List.of("pom.xml")),
                Map.of("id", "b", "targetPaths", List.of("pom.xml"))), allowed), "parallel tasks must touch disjoint files");
        assertNotNull(TaskGraph.planRefusal(List.of(Map.of("id", "a", "targetPaths", List.of("pom.xml"), "dependsOn", List.of("b")),
                Map.of("id", "b", "targetPaths", List.of("src/main/java/a/A.java"), "dependsOn", List.of("a"))), allowed), "cycle");
    }
}
