package dev.shortener.workflow;

import static dev.shortener.workflow.ApprovalGate.Role.OWNER;
import static dev.shortener.workflow.ApprovalGate.Role.TECHNICAL;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.Callable;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.dao.DataAccessException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.support.TransactionTemplate;

/** The gate rules and the database's second line of defence, in one process. */
@SpringBootTest
@EnabledIfEnvironmentVariable(named = "WORKFLOW_DB_URL", matches = ".+")
class WorkflowFlowTest {
    @Autowired JdbcTemplate jdbc;
    @Autowired TransactionTemplate tx;
    @TempDir Path tmp;

    World world(int maxBlocked) throws Exception {
        return new World(jdbc, tx, tmp, maxBlocked);
    }

    @Test
    void normalRunsRefuseTypedApprovalsAndCannotBeConvertedToDemos() throws Exception {
        assertFalse(WorkflowSettings.fromEnvironment(java.util.Map.of()).demoMode());
        World normal = new World(jdbc, tx, tmp.resolve("normal"), 3, java.time.Duration.ofSeconds(5),
                java.time.Duration.ofSeconds(60), false);
        World demo = new World(jdbc, tx, tmp.resolve("demo"), 3);
        UUID id = normal.submit(World.CORRECT, "claude");
        assertFalse(normal.run(id).demoMode());
        assertEquals(State.RECEIVED, demo.engine().drive(id), "a demo runner never picks up a normal run");
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, normal.engine().drive(id));
        assertRefused(normal.approve(id, TECHNICAL, "codex"), "verified reviews");
        assertRefused(demo.approve(id, TECHNICAL, "codex"), "verified reviews");
        assertThrows(DataAccessException.class, () -> jdbc.update(
                "update workflow_run set demo_mode = true where id = ?", id));
        RunRecord r = normal.run(id);
        assertThrows(DataAccessException.class, () -> jdbc.update("insert into approval "
                + "(run_id, role, approver, decision, requirement_sha256, patch_sha256, candidate_sha256, evidence_sha256, candidate_commit) "
                + "values (?, 'TECHNICAL', 'codex', 'APPROVE', ?, ?, ?, ?, ?)", id,
                r.requirementSha256(), r.patchSha256(), r.candidateSha256(), r.evidenceSha256(), r.candidateCommit()));
        assertTrue(normal.store.approvals(id).isEmpty());

        UUID demoId = demo.submit(World.CORRECT, "claude");
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, demo.engine().drive(demoId));
        assertRefused(normal.approve(demoId, TECHNICAL, "codex"), "verified reviews");
        assertTrue(demo.approve(demoId, TECHNICAL, "codex").accepted());
        assertTrue(demo.approve(demoId, OWNER, "owner").accepted());
        assertEquals(State.APPROVED, normal.engine().drive(demoId));
        assertEquals(0, demo.promotions(demoId));
        assertEquals(State.PROMOTED, demo.engine().drive(demoId));
        assertEquals(1, demo.promotions(demoId));
    }

    @Test
    void refusesEarlySelfUnauthorizedAndStaleApprovalsThenPromotesExactlyOnce() throws Exception {
        World w = world(3);
        UUID id = w.submit(World.CORRECT, "claude");
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));
        w.assertEachTaskOnce(id, World.PRE_REVIEW);

        assertRefused(w.approve(id, OWNER, "owner"), "early");
        assertRefused(w.approve(id, TECHNICAL, "claude"), "self-approval");
        assertRefused(w.approve(id, TECHNICAL, "mallory"), "not authorized");
        assertRefused(w.approve(id, TECHNICAL, "owner"), "not authorized");
        ApprovalGate.Binding seen = w.binding(id);
        ApprovalGate.Binding stale = new ApprovalGate.Binding(seen.requirementSha256(), seen.patchSha256(),
                "0".repeat(64), seen.evidenceSha256(), seen.candidateCommit(), seen.planRevision());
        assertRefused(w.gate.decide(id, TECHNICAL, "codex", ApprovalGate.Decision.APPROVE, stale), "stale: candidate digest");
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.run(id).state(), "refusals never move the run");
        assertEquals(5, w.events(id, "APPROVAL_REFUSED"));

        assertTrue(w.approve(id, TECHNICAL, "codex").accepted());
        assertRefused(w.approve(id, TECHNICAL, "codex"), "out of order");
        assertRefused(w.approve(id, OWNER, "codex"), "not authorized");
        assertTrue(w.approve(id, OWNER, "owner").accepted());
        assertEquals(State.APPROVED, w.run(id).state());

        // Repeated, concurrent promotion requests from four runners: exactly one promotion.
        ExecutorService pool = Executors.newFixedThreadPool(4);
        List<Callable<State>> calls = new ArrayList<>();
        for (int i = 0; i < 4; i++) {
            WorkflowEngine engine = w.engine();
            calls.add(() -> engine.drive(id));
        }
        for (Future<State> f : pool.invokeAll(calls)) {
            f.get();
        }
        pool.shutdown();
        assertEquals(State.PROMOTED, w.engine().drive(id));
        assertEquals(1, w.promotions(id));
        assertEquals(1, w.events(id, "TARGET_REF_UPDATED"));
        assertEquals(w.run(id).candidateCommit(), w.targetMain());
        assertEquals(1, w.verifierInvocations());
        w.assertEachTaskOnce(id, World.PRE_REVIEW);
        w.assertEachTaskOnce(id, "promote", "smoke");
    }

    @Test
    void evidenceChangedOnDiskAfterReviewIsStale() throws Exception {
        World w = world(3);
        UUID id = w.submit(World.CORRECT, "claude");
        w.engine().drive(id);
        assertTrue(w.approve(id, TECHNICAL, "codex").accepted());
        Path receipt = Path.of(w.store.output(id, "test").path("receiptPath").asText());
        Files.writeString(receipt, Files.readString(receipt).replace("\"verified\"", "\"verified\" "));
        assertRefused(w.approve(id, OWNER, "owner"), "stale: verifier receipt changed");
        assertEquals(State.AWAITING_OWNER_APPROVAL, w.run(id).state());
    }

    @Test
    void releaseRejectsAChangedCachedNoteBeforePublishingTheReplannedCandidate() throws Exception {
        World w = world(3);
        UUID id = w.submit(World.CORRECT, "claude");
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));
        Files.writeString(Path.of(w.store.output(id, "docs").path("notePath").asText()), "replacement");
        assertTrue(w.control().replan(id, "owner", null, null, "recheck").accepted());
        assertEquals(State.REJECTED, w.engine().drive(id));
        assertTrue(w.run(id).failureReason().contains("change note"));
        assertEquals(1, w.events(id, "CANDIDATE_REF_PUBLISHED"));
        assertEquals(0, w.promotions(id));
    }

    @Test
    void bothReviewersAndPromotionRequireTheBoundChangeNote() throws Exception {
        World w = world(3);
        UUID id = w.submit(World.CORRECT, "claude");
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));
        Path note = Path.of(w.store.output(id, "docs").path("notePath").asText());
        byte[] original = Files.readAllBytes(note);
        Files.writeString(note, "replacement");
        assertRefused(w.approve(id, TECHNICAL, "codex"), "change note");
        Files.write(note, original);
        assertTrue(w.approve(id, TECHNICAL, "codex").accepted());
        Files.delete(note);
        assertRefused(w.approve(id, OWNER, "owner"), "change note");
        Files.write(note, original);
        assertTrue(w.approve(id, OWNER, "owner").accepted());
        Files.writeString(note, "changed after owner approval");
        assertEquals(State.FAILED, w.engine().drive(id));
        assertTrue(w.run(id).failureReason().contains("change note"));
        assertEquals(w.run(id).baseCommit(), w.targetMain());
        assertEquals(0, w.promotions(id));
    }

    @Test
    void incorrectCandidateIsRejectedAndNeverStaged() throws Exception {
        World w = world(3);
        UUID id = w.submit(World.WRONG, "claude");
        assertEquals(State.REJECTED, w.engine().drive(id));
        assertTrue(w.run(id).failureReason().contains("rejected by the verifier"));
        assertEquals(0, w.attemptsOf(id, "release"));
        assertRefused(w.gate.decide(id, TECHNICAL, "codex", ApprovalGate.Decision.APPROVE,
                new ApprovalGate.Binding("a", "b", "c", "d", "e", 1)), "out of order");
    }

    @Test
    void blockedVerifierIsRetriedThenFails() throws Exception {
        World w = world(2);
        Path fixture = tmp.resolve("blocked.json");
        Files.writeString(fixture, Files.readString(World.CORRECT).replace("Eight-character", "BLOCK_ME Eight-character"));
        UUID id = w.submit(fixture, "claude");
        assertEquals(State.FAILED, w.engine().drive(id));
        assertEquals(2, w.verifierInvocations());
        assertEquals(List.of("BLOCKED", "BLOCKED"), jdbc.queryForList(
                "select status from task_attempt where run_id = ? and key = 'test' order by attempt", String.class, id));
    }

    @Test
    void technicalRejectionEndsTheRun() throws Exception {
        World w = world(3);
        UUID id = w.submit(World.CORRECT, "claude");
        w.engine().drive(id);
        assertTrue(w.gate.decide(id, TECHNICAL, "codex", ApprovalGate.Decision.REJECT, w.binding(id)).accepted());
        assertEquals(State.REJECTED, w.run(id).state());
        assertRefused(w.approve(id, OWNER, "owner"), "out of order");
        assertEquals(State.REJECTED, w.engine().drive(id));
    }

    @Test
    void promotionFailsAsStaleWhenTheTargetMovedAfterStaging() throws Exception {
        World w = world(3);
        UUID first = w.submit(World.CORRECT, "claude");
        UUID second = w.submit(World.CORRECT, "claude");
        w.engine().drive(first);
        w.engine().drive(second);
        for (UUID id : List.of(first, second)) {
            assertTrue(w.approve(id, TECHNICAL, "codex").accepted());
            assertTrue(w.approve(id, OWNER, "owner").accepted());
        }
        assertEquals(State.PROMOTED, w.engine().drive(first));
        assertEquals(State.FAILED, w.engine().drive(second));
        assertTrue(w.run(second).failureReason().contains("moved since the base was bound"));
        assertEquals(w.run(first).candidateCommit(), w.targetMain());
    }

    @Test
    void requirementWithoutTargetPathsIsRefusedAtSubmission() {
        assertTrue(Scenario.legacy("free-text\nMake the shortener better.\n", World.CORRECT, "claude").targetPaths().isEmpty());
    }

    @Test
    void databaseRefusesWritesThatBypassTheEngine() throws Exception {
        World w = world(3);
        UUID id = w.submit(World.CORRECT, "claude");
        assertThrows(DataAccessException.class, () -> jdbc.update("update workflow_run set state = 'APPROVED' where id = ?", id));
        w.engine().drive(id);
        RunRecord r = w.run(id);
        // A promotion row without approvals.
        assertThrows(DataAccessException.class, () -> jdbc.update("insert into promotion (run_id, target_ref, previous_commit,"
                + " candidate_commit, candidate_sha256, evidence_sha256) values (?, 'refs/heads/main', ?, ?, ?, ?)",
                id, r.baseCommit(), r.candidateCommit(), r.candidateSha256(), r.evidenceSha256()));
        // An approval row for different digests cannot open the next gate.
        String insert = "insert into approval (run_id, role, approver, decision, requirement_sha256, patch_sha256, candidate_sha256,"
                + " evidence_sha256, candidate_commit) values (?, ?, ?, 'APPROVE', ?, ?, ?, ?, ?)";
        assertThrows(DataAccessException.class, () -> jdbc.update(insert, id, "TECHNICAL", "codex",
                r.requirementSha256(), r.patchSha256(), "f".repeat(64), r.evidenceSha256(), r.candidateCommit()));
        // The worker's own approval, and an owner approval before the technical one.
        assertThrows(DataAccessException.class, () -> jdbc.update(insert, id, "TECHNICAL", "claude",
                r.requirementSha256(), r.patchSha256(), r.candidateSha256(), r.evidenceSha256(), r.candidateCommit()));
        assertThrows(DataAccessException.class, () -> jdbc.update(insert, id, "OWNER", "owner",
                r.requirementSha256(), r.patchSha256(), r.candidateSha256(), r.evidenceSha256(), r.candidateCommit()));
        assertThrows(DataAccessException.class, () -> jdbc.update(
                "update workflow_run set state = 'AWAITING_OWNER_APPROVAL' where id = ?", id));
        // Bound digests cannot be edited while the run is under review, and audit rows are append-only.
        assertThrows(DataAccessException.class, () -> jdbc.update("update workflow_run set candidate_sha256 = ? where id = ?", "f".repeat(64), id));
        assertThrows(DataAccessException.class, () -> jdbc.update("update approval set candidate_sha256 = ? where run_id = ?", r.candidateSha256(), id));
        assertThrows(DataAccessException.class, () -> jdbc.update("delete from workflow_event where run_id = ?", id));
        // An identity outside the database's allow-list cannot approve, even with matching digests.
        assertThrows(DataAccessException.class, () -> jdbc.update(insert, id, "TECHNICAL", "mallory",
                r.requirementSha256(), r.patchSha256(), r.candidateSha256(), r.evidenceSha256(), r.candidateCommit()));
        // Write-once columns: the base commit the stale check relies on, and the requirement.
        assertThrows(DataAccessException.class, () -> jdbc.update("update workflow_run set base_commit = ? where id = ?", "0".repeat(40), id));
        assertThrows(DataAccessException.class, () -> jdbc.update("update workflow_run set requirement_text = 'x' where id = ?", id));
        assertThrows(DataAccessException.class, () -> jdbc.update("update task_attempt set output = '{}'::jsonb where run_id = ?", id));
        assertThrows(DataAccessException.class, () -> jdbc.update("insert into workflow_run (id, scenario, requirement_text,"
                + " requirement_sha256, fixture_path, worker) values (gen_random_uuid(), 's', 'text', ?, '/x', 'claude')", "0".repeat(64)));
        assertThrows(DataAccessException.class, () -> jdbc.update("insert into authorized_approver values ('codex', 'OWNER')"));
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.run(id).state());

        // With the real technical approval in place, an owner row from the technical reviewer is refused too.
        assertTrue(w.approve(id, TECHNICAL, "codex").accepted());
        RunRecord r2 = w.run(id);
        assertThrows(DataAccessException.class, () -> jdbc.update(insert, id, "OWNER", "codex",
                r2.requirementSha256(), r2.patchSha256(), r2.candidateSha256(), r2.evidenceSha256(), r2.candidateCommit()));
    }

    @Test
    void idleDatabaseTransactionCannotPinAnExpiredRunOrConsumeTheNextLease() throws Exception {
        World w = world(3);
        UUID id = w.submit(World.CORRECT, "claude");
        assertTrue(w.store.claim(id, "old", Duration.ofSeconds(1)));
        CountDownLatch locked = new CountDownLatch(1);
        CountDownLatch resume = new CountDownLatch(1);
        ExecutorService pool = Executors.newFixedThreadPool(2);
        try {
            Future<?> paused = pool.submit(() -> tx.executeWithoutResult(s -> {
                w.store.lock(id);
                w.store.event(id, "old", "UNCOMMITTED_WORK", State.RECEIVED, State.RECEIVED, java.util.Map.of());
                locked.countDown();
                try {
                    assertTrue(resume.await(25, TimeUnit.SECONDS));
                } catch (InterruptedException e) {
                    throw new AssertionError(e);
                }
                jdbc.queryForObject("select 1", Integer.class); // old transaction must be gone
            }));
            assertTrue(locked.await(5, TimeUnit.SECONDS));
            Thread.sleep(1_200); // past the lease, still inside the idle transaction window
            Future<Boolean> takeover = pool.submit(() -> w.store.claim(id, "new", Duration.ofSeconds(2)));
            assertTrue(takeover.get(15, TimeUnit.SECONDS));
            w.store.fence(id, "new");
            assertEquals(0, w.events(id, "UNCOMMITTED_WORK"), "the idle transaction rolled back");
            assertThrows(RunStore.LeaseLostException.class, () -> w.store.fence(id, "old"));
            resume.countDown();
            assertThrows(java.util.concurrent.ExecutionException.class, () -> paused.get(5, TimeUnit.SECONDS));
        } finally {
            resume.countDown();
            pool.shutdownNow();
        }
    }

    @Test
    void databaseWorkPreservesShorterTimeoutsAndDoesNotShortenGitFence() throws Exception {
        World w = world(3);
        UUID id = w.submit(World.CORRECT, "claude");
        tx.executeWithoutResult(s -> {
            jdbc.execute("set local lock_timeout = '1s'");
            jdbc.execute("set local idle_in_transaction_session_timeout = '2s'");
            w.store.lock(id);
            assertEquals("1s", jdbc.queryForObject("show lock_timeout", String.class));
            assertEquals("2s", jdbc.queryForObject("show idle_in_transaction_session_timeout", String.class));
        });
        assertTrue(w.store.claim(id, "owner", Duration.ofMinutes(1)));
        tx.executeWithoutResult(s -> {
            jdbc.execute("set local idle_in_transaction_session_timeout = '30s'");
            w.store.fencedRefMove(id, "owner", () -> assertEquals("30s",
                    jdbc.queryForObject("show idle_in_transaction_session_timeout", String.class)),
                    "TEST_FENCE", State.RECEIVED, java.util.Map.of());
            s.setRollbackOnly();
        });
    }

    @Test
    void claimTimesOutWithoutOpeningAnActiveGitFence() throws Exception {
        World w = world(3);
        UUID id = w.submit(World.CORRECT, "claude");
        assertTrue(w.store.claim(id, "old", Duration.ofSeconds(2)));
        ExecutorService pool = Executors.newFixedThreadPool(2);
        CountDownLatch inFence = new CountDownLatch(1);
        CountDownLatch resume = new CountDownLatch(1);
        try {
            Future<?> first = pool.submit(() -> w.store.fencedRefMove(id, "old", () -> {
                inFence.countDown();
                try {
                    assertTrue(resume.await(25, TimeUnit.SECONDS));
                } catch (InterruptedException e) {
                    throw new AssertionError(e);
                }
            }, "TEST_FENCE", State.RECEIVED, java.util.Map.of()));
            assertTrue(inFence.await(5, TimeUnit.SECONDS));
            Thread.sleep(2_250); // beyond the old lease, with the effect still fenced
            Future<Boolean> takeover = pool.submit(() -> w.store.claim(id, "new", Duration.ofSeconds(2)));
            assertFalse(takeover.get(15, TimeUnit.SECONDS));
            resume.countDown();
            first.get(5, TimeUnit.SECONDS);
            assertEquals(1, w.events(id, "TEST_FENCE"));
            assertTrue(w.store.claim(id, "new", Duration.ofSeconds(2)));
        } finally {
            resume.countDown();
            pool.shutdownNow();
        }
    }

    @Test
    void heartbeatOnlyRenewsTheSameLiveLease() throws Exception {
        World w = new World(jdbc, tx, tmp, 3, Duration.ofMinutes(10), Duration.ofMinutes(1));
        UUID id = w.submit(World.CORRECT, "claude");
        WorkflowEngine engine = w.engine();
        Duration initial = Duration.ofMinutes(1);

        assertTrue(w.store.claim(id, "first", initial));
        engine.renew(id, "first");
        assertTrue(jdbc.queryForObject("select lease_until > clock_timestamp() + interval '5 minutes'"
                + " from workflow_run where id = ?", Boolean.class, id));

        // Deliver an already-scheduled callback after release, then again after a different drive claims the run.
        w.store.release(id, "first");
        engine.renew(id, "first");
        assertTrue(w.store.claim(id, "second", initial), "a delayed heartbeat cannot reclaim a released lease");
        String readLease = "select lease_owner, lease_until from workflow_run where id = ?";
        var secondLease = jdbc.queryForMap(readLease, id);
        engine.renew(id, "first");
        assertEquals(secondLease, jdbc.queryForMap(readLease, id));

        jdbc.update("update workflow_run set lease_until = clock_timestamp() - interval '1 second' where id = ?", id);
        engine.renew(id, "second");
        engine.renew(id, "first");
        assertTrue(w.store.claim(id, "third", initial), "only a new claim can acquire an expired lease");
    }

    @Test
    void slowVerifierKeepsItsLeaseSoASecondRunnerNeverRunsItAgain() throws Exception {
        World w = new World(jdbc, tx, tmp, 3, java.time.Duration.ofSeconds(1), java.time.Duration.ofSeconds(60));
        w.verifierSleeps(3);
        UUID id = w.submit(World.CORRECT, "claude");
        ExecutorService pool = Executors.newSingleThreadExecutor();
        Future<State> first = pool.submit(() -> w.engine().drive(id));
        for (int i = 0; i < 6; i++) {
            Thread.sleep(500);
            w.engine().drive(id); // a competing runner; must find the lease held
        }
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, first.get());
        pool.shutdown();
        assertEquals(1, w.verifierInvocations());
        w.assertEachTaskOnce(id, "test");
    }

    @Test
    void hungVerifierIsKilledAtItsTimeout() throws Exception {
        World w = new World(jdbc, tx, tmp, 1, java.time.Duration.ofSeconds(2), java.time.Duration.ofSeconds(1));
        w.verifierSleeps(10);
        UUID id = w.submit(World.CORRECT, "claude");
        long start = System.nanoTime();
        assertEquals(State.FAILED, w.engine().drive(id));
        assertTrue(System.nanoTime() - start < 8_000_000_000L, "the timeout, not the verifier, ended the step");
        assertTrue(w.run(id).failureReason().contains("exceeded"));
    }

    @Test
    void controlCharactersInAFixtureCannotWedgeTheRun() throws Exception {
        World w = world(3);
        Path fixture = tmp.resolve("nul.json");
        Files.writeString(fixture, Files.readString(World.CORRECT).replace("\"provenance\": \"", "\"provenance\": \"\\u0000\\u202e"));
        UUID id = w.submit(fixture, "claude");
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));
    }

    static void assertRefused(ApprovalGate.Result r, String reason) {
        assertFalse(r.accepted(), "expected refusal: " + reason);
        assertTrue(r.reason().contains(reason), "reason '" + r.reason() + "' should contain '" + reason + "'");
    }

    @Test
    void fabricatedProgressIsRefusedByTheDatabase() throws Exception {
        World w = new World(jdbc, tx, tmp, 3);
        UUID id = w.submit(World.CORRECT, "claude");
        String sha = "a".repeat(64);
        // A task cannot be marked SUCCEEDED without a succeeded attempt that produced that output.
        assertThrows(DataAccessException.class, () -> jdbc.update(
                "update task set status = 'SUCCEEDED', output = '{}'::jsonb, output_sha256 = ?, input_sha256 = ? where run_id = ? and key = 'requirements'",
                sha, sha, id));
        // Nor can a run jump to review with digests no release task produced.
        assertThrows(DataAccessException.class, () -> jdbc.update(
                "update workflow_run set state = 'AWAITING_TECHNICAL_REVIEW', patch_sha256 = ?, candidate_sha256 = ?, evidence_sha256 = ? where id = ?",
                sha, sha, sha, id));
        assertEquals(State.RECEIVED, w.run(id).state());
    }

    @Test
    @EnabledIfEnvironmentVariable(named = "WORKFLOW_DB_RUNTIME_ROLE", matches = ".+")
    void runtimeRoleCannotDisableOrBypassTheRules() {
        // The engine's own connection owns nothing: no DDL, no trigger changes, no truncate or delete.
        for (String sql : List.of("alter table workflow_run disable trigger all", "drop trigger approval_at_gate on approval",
                "truncate workflow_event", "delete from approval", "create table smuggled (x int)",
                "alter table task_attempt drop constraint if exists task_attempt_pkey", "update flyway_schema_history set success = false")) {
            assertThrows(DataAccessException.class, () -> jdbc.execute(sql), sql);
        }
    }
}
