package dev.shortener.workflow;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * The milestone acceptance test. The runner is a separate JVM that is killed with
 * SIGKILL (or halts itself at a named point, which is the same to PostgreSQL). A new
 * runner process then resumes. Approvals are given by separate CLI processes.
 */
@SpringBootTest
@EnabledIfEnvironmentVariable(named = "WORKFLOW_DB_URL", matches = ".+")
class KillAndResumeTest {
    @Autowired JdbcTemplate jdbc;
    @Autowired TransactionTemplate tx;
    @TempDir Path tmp;

    @Test
    void runnerKilledAtTheApprovalGateResumesWithoutRepeatingAnyStep() throws Exception {
        World w = new World(jdbc, tx, tmp, 3);
        UUID id = w.submit(World.CORRECT, "claude");

        Process runner = cli(w, Map.of(), "serve", "--poll-ms", "200", "--run", id.toString());
        awaitState(w, id, State.AWAITING_TECHNICAL_REVIEW, 60);
        runner.destroyForcibly().waitFor(10, TimeUnit.SECONDS); // SIGKILL at the gate
        assertEquals(137, runner.exitValue());

        String[] binding = bindingArgs(w, id);
        assertEquals(3, approve(w, id, "owner", "owner", binding), "early owner approval");
        assertEquals(3, approve(w, id, "technical", "claude", binding), "worker self-approval");
        String[] stale = binding.clone();
        stale[5] = "0".repeat(64); // candidate digest
        assertEquals(3, approve(w, id, "technical", "codex", stale), "stale approval");
        assertEquals(0, approve(w, id, "technical", "codex", binding));
        assertEquals(0, approve(w, id, "owner", "owner", binding));
        assertEquals(State.APPROVED, w.run(id).state(), "no runner is alive, so nothing promotes yet");

        Process resumed = cli(w, Map.of(), "serve", "--poll-ms", "200", "--run", id.toString());
        try {
            awaitState(w, id, State.PROMOTED, 60);
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(30);
            while (w.store.task(id, "smoke").status() != TaskRecord.Status.SUCCEEDED && System.nanoTime() < deadline) {
                Thread.sleep(100);
            }
            assertEquals(TaskRecord.Status.SUCCEEDED, w.store.task(id, "smoke").status(), "the smoke check passed");
        } finally {
            resumed.destroyForcibly().waitFor(10, TimeUnit.SECONDS);
        }
        // Repeated promotion requests after the fact change nothing.
        assertEquals(0, cli(w, Map.of(), "promote", "--run", id.toString()).waitFor());
        assertEquals(0, cli(w, Map.of(), "promote", "--run", id.toString()).waitFor());

        w.assertEachTaskOnce(id, World.PRE_REVIEW);
        w.assertEachTaskOnce(id, "promote", "smoke");
        assertEquals(1, w.verifierInvocations(), "tests ran once");
        assertEquals(1, w.promotions(id));
        assertEquals(1, w.events(id, "TARGET_REF_UPDATED"));
        assertEquals(3, w.events(id, "APPROVAL_REFUSED"));
        assertEquals(w.run(id).candidateCommit(), w.targetMain());
    }

    @Test
    void crashAfterTheVerifierFinishedAdoptsItsReceiptInsteadOfRerunning() throws Exception {
        World w = new World(jdbc, tx, tmp, 3);
        UUID id = w.submit(World.CORRECT, "claude");
        Process crashed = cli(w, Map.of("WORKFLOW_CRASH_AT", "after-effect:test"), "run", "--run", id.toString());
        assertEquals(137, crashed.waitFor());
        assertEquals(State.EXECUTING, w.run(id).state(), "the verifier's result was never committed");
        assertEquals(1, w.verifierInvocations());

        Thread.sleep(2_500); // let the dead runner's lease expire
        assertEquals(0, cli(w, Map.of(), "run", "--run", id.toString()).waitFor());
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.run(id).state());
        assertEquals(1, w.verifierInvocations(), "the finished receipt was adopted, the candidate did not run again");
        assertEquals(1, w.events(id, "VERIFIER_RECEIPT_ADOPTED"));
        Map<String, Object> verify = w.attempts(id).stream().filter(a -> a.get("key").equals("test")).findFirst().orElseThrow();
        assertEquals(1, verify.get("attempt"));
        assertEquals(true, verify.get("recovered"));
        w.assertEachTaskOnce(id, World.PRE_REVIEW);
    }

    @Test
    void changedAuthorityAfterTheRefMovedRequiresReconciliation() throws Exception {
        World w = new World(jdbc, tx, tmp, 3);
        UUID id = w.submit(World.CORRECT, "claude");
        w.engine().drive(id);
        assertTrue(w.approve(id, ApprovalGate.Role.TECHNICAL, "codex").accepted());
        assertTrue(w.approve(id, ApprovalGate.Role.OWNER, "owner").accepted());
        assertEquals(137, cli(w, Map.of("WORKFLOW_CRASH_AT", "after-effect:promote"),
                "promote", "--run", id.toString()).waitFor());
        String applied = w.targetMain();
        assertEquals(w.run(id).candidateCommit(), applied);
        Thread.sleep(2_500);
        assertEquals(1, cli(w, Map.of("WORKFLOW_OWNERS", "different-owner"),
                "promote", "--run", id.toString()).waitFor());
        assertTrue(w.run(id).failureReason().startsWith("Reconciliation required"));
        assertEquals(applied, w.targetMain());
        assertEquals(1, w.events(id, "TARGET_REF_UPDATED"));
        assertEquals(1, w.events(id, "PROMOTION_RECONCILIATION_REQUIRED"));
        assertEquals(0, w.promotions(id));
    }

    @Test
    void crashAfterTheTargetRefMovedIsReconciledNotRepeated() throws Exception {
        World w = new World(jdbc, tx, tmp, 3);
        UUID id = w.submit(World.CORRECT, "claude");
        w.engine().drive(id);
        assertTrue(w.approve(id, ApprovalGate.Role.TECHNICAL, "codex").accepted());
        assertTrue(w.approve(id, ApprovalGate.Role.OWNER, "owner").accepted());

        Process crashed = cli(w, Map.of("WORKFLOW_CRASH_AT", "after-effect:promote"), "promote", "--run", id.toString());
        assertEquals(137, crashed.waitFor());
        assertEquals(State.APPROVED, w.run(id).state());
        assertEquals(w.run(id).candidateCommit(), w.targetMain(), "the outside effect happened before the crash");
        assertEquals(0, w.promotions(id));

        Thread.sleep(2_500);
        assertEquals(0, cli(w, Map.of(), "promote", "--run", id.toString()).waitFor());
        assertEquals(State.PROMOTED, w.run(id).state());
        assertEquals(1, w.promotions(id));
        assertEquals(1, w.events(id, "TARGET_REF_UPDATED"), "the ref was moved once");
        assertEquals(1, w.events(id, "PROMOTION_ALREADY_APPLIED"));
        w.assertEachTaskOnce(id, "promote");
    }

    @Test
    void evidenceLostAfterTheRefMovedIsAnIncidentOnThePromotedRunNotAFailure() throws Exception {
        World w = new World(jdbc, tx, tmp, 3);
        UUID id = w.submit(World.CORRECT, "claude");
        w.engine().drive(id);
        assertTrue(w.approve(id, ApprovalGate.Role.TECHNICAL, "codex").accepted());
        assertTrue(w.approve(id, ApprovalGate.Role.OWNER, "owner").accepted());
        assertEquals(137, cli(w, Map.of("WORKFLOW_CRASH_AT", "after-effect:promote"), "promote", "--run", id.toString()).waitFor());
        assertEquals(w.run(id).candidateCommit(), w.targetMain());
        Files.delete(Path.of(w.store.output(id, "release").path("receiptPath").asText())); // evidence lost before restart

        Thread.sleep(2_500);
        cli(w, Map.of(), "promote", "--run", id.toString()).waitFor();
        assertEquals(State.PROMOTED, w.run(id).state(), "the ref holds the candidate, so the run is PROMOTED, never FAILED");
        assertEquals(1, w.events(id, "PROMOTION_INTEGRITY_INCIDENT"));
        assertEquals(1, w.events(id, "TARGET_REF_UPDATED"));
        assertEquals(1, w.promotions(id));
    }

    @Test
    void runnerPausedAfterItsFinalFenceBlocksTakeoverUntilItsRefMoveIsRecorded() throws Exception {
        World w = new World(jdbc, tx, tmp, 3);
        UUID id = w.submit(World.CORRECT, "claude");
        w.engine().drive(id);
        assertTrue(w.approve(id, ApprovalGate.Role.TECHNICAL, "codex").accepted());
        assertTrue(w.approve(id, ApprovalGate.Role.OWNER, "owner").accepted());
        Files.createDirectories(w.home);
        Files.writeString(w.home.resolve("pause-after-fence"), "4"); // past the 2 s lease, holding the fence
        Process first = cli(w, Map.of(), "promote", "--run", id.toString());
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(60);
        while (w.store.tasks(id).stream().noneMatch(t -> t.key().equals("promote") && t.status() == TaskRecord.Status.RUNNING)
                && System.nanoTime() < deadline) {
            Thread.sleep(50);
        }
        Thread.sleep(2_500); // the first runner's lease has expired while it sits between fence and ref move
        Files.delete(w.home.resolve("pause-after-fence"));
        Process second = cli(w, Map.of(), "promote", "--run", id.toString());
        assertTrue(second.waitFor(90, TimeUnit.SECONDS));
        assertTrue(first.waitFor(90, TimeUnit.SECONDS));
        if (w.run(id).state() != State.PROMOTED) {
            assertEquals(0, cli(w, Map.of(), "promote", "--run", id.toString()).waitFor());
        }
        assertEquals(State.PROMOTED, w.run(id).state());
        assertEquals(1, w.events(id, "TARGET_REF_UPDATED"), "the ref moved exactly once, with its receipt");
        assertEquals(1, w.promotions(id));
        assertEquals(w.run(id).candidateCommit(), w.targetMain());
    }

    @Test
    void databaseFailureRightAfterTheRefMovedNeverRecordsAFailureAndIsReconciled() throws Exception {
        World w = new World(jdbc, tx, tmp, 3);
        UUID id = w.submit(World.CORRECT, "claude");
        w.engine().drive(id);
        assertTrue(w.approve(id, ApprovalGate.Role.TECHNICAL, "codex").accepted());
        assertTrue(w.approve(id, ApprovalGate.Role.OWNER, "owner").accepted());

        Process faulted = cli(w, Map.of("WORKFLOW_FAIL_RECORD_AT", "promote"), "promote", "--run", id.toString());
        assertTrue(faulted.waitFor(60, TimeUnit.SECONDS));
        assertTrue(faulted.exitValue() != 0, "a promote whose result could not be recorded does not report success");
        assertEquals(State.APPROVED, w.run(id).state(), "not FAILED: the ref moved, so the attempt stays open for recovery");
        assertEquals(w.run(id).candidateCommit(), w.targetMain(), "the compare-and-swap happened before the fault");
        assertEquals(0, w.promotions(id));
        assertEquals(TaskRecord.Status.RUNNING, w.store.task(id, "promote").status());

        Thread.sleep(2_500);
        assertEquals(0, cli(w, Map.of(), "promote", "--run", id.toString()).waitFor());
        assertEquals(State.PROMOTED, w.run(id).state());
        assertEquals(1, w.promotions(id));
        assertEquals(1, w.events(id, "TARGET_REF_UPDATED"), "the ref was moved once");
        assertEquals(1, w.events(id, "PROMOTION_ALREADY_APPLIED"));
        assertEquals(TaskRecord.Status.SUCCEEDED, w.store.task(id, "smoke").status());
    }

    @Test
    void aRecordedPromotionIsNeverRepeatedEvenAfterMainWasMovedBack() throws Exception {
        World w = new World(jdbc, tx, tmp, 3);
        UUID id = w.submit(World.CORRECT, "claude");
        w.engine().drive(id);
        assertTrue(w.approve(id, ApprovalGate.Role.TECHNICAL, "codex").accepted());
        assertTrue(w.approve(id, ApprovalGate.Role.OWNER, "owner").accepted());
        Process faulted = cli(w, Map.of("WORKFLOW_FAIL_RECORD_AT", "promote"), "promote", "--run", id.toString());
        assertTrue(faulted.waitFor(60, TimeUnit.SECONDS));
        assertEquals(1, w.events(id, "TARGET_REF_UPDATED"), "the move and its receipt committed together");
        // Someone else resets main to the base before this run is recovered.
        RunRecord r = w.run(id);
        Git.must(w.target(), "update-ref", "refs/heads/main", r.baseCommit(), r.candidateCommit());

        Thread.sleep(2_500);
        cli(w, Map.of(), "promote", "--run", id.toString()).waitFor();
        assertEquals(State.PROMOTED, w.run(id).state(), "the receipt says this run promoted");
        assertEquals(1, w.events(id, "TARGET_REF_UPDATED"), "the promotion was not issued a second time");
        assertEquals(1, w.events(id, "TARGET_MOVED_AFTER_PROMOTION"));
        assertEquals(r.baseCommit(), w.targetMain(), "the later move is reported, not overwritten");
        assertEquals(0, w.events(id, "TARGET_REF_RESTORED"), "smoke does not roll back a ref it does not own");
        assertEquals(1, w.events(id, "SMOKE_INCONCLUSIVE"));
    }

    @Test
    void pausedRunnerThatLostItsLeaseCannotRecordAfterAnotherRunnerTookOver() throws Exception {
        World w = new World(jdbc, tx, tmp, 3);
        UUID id = w.submit(World.CORRECT, "claude");
        Files.createDirectories(w.home);
        Files.writeString(w.home.resolve("slow-proposals"), "4");
        Process paused = cli(w, Map.of(), "run", "--run", id.toString());
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(60);
        while (w.store.tasks(id).stream().noneMatch(t -> t.key().equals("impl-main") && t.status() == TaskRecord.Status.RUNNING)
                && System.nanoTime() < deadline) {
            Thread.sleep(50);
        }
        assertEquals(TaskRecord.Status.RUNNING, w.store.task(id, "impl-main").status());
        signal("STOP", paused.pid()); // a stop-the-world pause: no work, no heartbeat
        try {
            Thread.sleep(3_000); // past the 2 s lease
            Files.delete(w.home.resolve("slow-proposals"));
            Process replacement = cli(w, Map.of(), "run", "--run", id.toString());
            try {
                assertTrue(replacement.waitFor(60, TimeUnit.SECONDS), "the replacement cannot wait indefinitely for a lock");
                assertEquals(0, replacement.exitValue(), "a second runner took over");
            } finally {
                if (replacement.isAlive()) replacement.destroyForcibly().waitFor(10, TimeUnit.SECONDS);
            }
            assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.run(id).state());
        } finally {
            signal("CONT", paused.pid());
        }
        RunRecord before = w.run(id);
        int events = w.events(id, "TASK_SUCCEEDED");
        assertTrue(paused.waitFor(60, TimeUnit.SECONDS), "the paused runner gives up once it wakes");
        RunRecord after = w.run(id);
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, after.state());
        assertEquals(before.candidateSha256(), after.candidateSha256());
        assertEquals(before.evidenceSha256(), after.evidenceSha256());
        assertEquals(events, w.events(id, "TASK_SUCCEEDED"), "the woken runner recorded nothing");
        w.assertEachTaskOnce(id, World.PRE_REVIEW);
        assertEquals(1, w.verifierInvocations());
    }

    private static void signal(String sig, long pid) throws Exception {
        assertEquals(0, new ProcessBuilder("kill", "-" + sig, Long.toString(pid)).start().waitFor());
    }

    @Test
    void runnerKilledWhileTheVerifierRunsStopsTheOrphanAndVerifiesOnce() throws Exception {
        World w = new World(jdbc, tx, tmp, 3);
        Files.createFile(w.verifierRoot.resolve("pause-first"));
        Path paused = w.verifierRoot.resolve("first-paused");
        UUID id = w.submit(World.CORRECT, "claude");
        Path attemptDir = w.settings.runDir(id).resolve("tasks/test-r1-a1");
        Process runner = cli(w, Map.of(), "run", "--run", id.toString());
        try {
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(30);
            Path pidFile = null;
            while (runner.isAlive() && System.nanoTime() < deadline) {
                pidFile = claimFile(attemptDir, "verifier.pid");
                if (Files.exists(paused) && pidFile != null && Files.size(pidFile) > 0) break;
                Thread.sleep(50);
            }
            assertTrue(Files.exists(paused) && pidFile != null && Files.size(pidFile) > 0,
                    "first verifier is paused and its pid is recorded");
            runner.destroyForcibly().waitFor(10, TimeUnit.SECONDS);
            Thread.sleep(2_500); // wait for the dead runner's two-second lease
            assertEquals(0, cli(w, Map.of(), "run", "--run", id.toString()).waitFor());
        } finally {
            runner.destroyForcibly();
            Files.deleteIfExists(paused);
        }
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.run(id).state());
        assertEquals(1, w.events(id, "VERIFIER_ORPHAN_KILLED"), "the dead runner's verifier was stopped");
        assertEquals(2, w.verifierInvocations(), "the unfinished verification was started again, once");
        int finished = 0;
        try (var claims = Files.list(attemptDir)) {
            for (Path claim : claims.toList()) {
                finished += VerifyTask.finishedReceipts(claim.resolve("receipts")).size();
            }
        }
        assertEquals(1, finished, "only one verification finished");
        try (var claims = Files.list(attemptDir)) {
            assertEquals(2, claims.count(), "each runner worked in its own claim directory");
        }
    }

    /** The named file in any claim directory of an attempt, or null. */
    private static Path claimFile(Path attemptDir, String name) throws Exception {
        if (!Files.isDirectory(attemptDir)) {
            return null;
        }
        try (var claims = Files.list(attemptDir)) {
            return claims.map(c -> c.resolve(name)).filter(Files::isRegularFile).findFirst().orElse(null);
        }
    }

    private static int approve(World w, UUID id, String role, String who, String[] binding) throws Exception {
        List<String> args = new ArrayList<>(List.of("approve", "--run", id.toString(), "--role", role, "--as", who));
        args.addAll(List.of(binding));
        return cli(w, Map.of(), args.toArray(String[]::new)).waitFor();
    }

    private static String[] bindingArgs(World w, UUID id) {
        RunRecord r = w.run(id);
        return new String[]{"--requirement-sha256", r.requirementSha256(), "--patch-sha256", r.patchSha256(),
                "--candidate-sha256", r.candidateSha256(), "--evidence-sha256", r.evidenceSha256(), "--commit", r.candidateCommit(),
                "--plan-revision", Integer.toString(r.planRevision())};
    }

    /** Starts the workflow CLI as its own JVM, with this world's settings. */
    static Process cli(World w, Map<String, String> extraEnv, String... args) throws IOException {
        List<String> cmd = new ArrayList<>(List.of(Path.of(System.getProperty("java.home"), "bin", "java").toString(),
                "-cp", System.getProperty("java.class.path"), WorkflowApplication.class.getName()));
        cmd.addAll(List.of(args));
        ProcessBuilder pb = new ProcessBuilder(cmd);
        Map<String, String> env = pb.environment();
        env.put("WORKFLOW_DEMO_MODE", "true");
        env.put("WORKFLOW_HOME", w.home.toString());
        env.put("WORKFLOW_VERIFIER_ROOT", w.verifierRoot.toString());
        env.put("WORKFLOW_LEASE_SECONDS", "2");
        env.put("WORKFLOW_TEST_HOOKS", "enabled");
        env.remove("WORKFLOW_CRASH_AT");
        env.putAll(extraEnv);
        Path log = Files.createTempFile(w.root, "cli-" + args[0] + "-", ".log");
        pb.redirectErrorStream(true).redirectOutput(log.toFile());
        return pb.start();
    }

    static void awaitState(World w, UUID id, State wanted, int seconds) throws Exception {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(seconds);
        while (System.nanoTime() < deadline) {
            if (w.run(id).state() == wanted) {
                return;
            }
            Thread.sleep(100);
        }
        throw new AssertionError("run " + id + " is " + w.run(id).state() + ", wanted " + wanted + "; logs in " + w.root
                + "\n" + tail(w.root));
    }

    private static String tail(Path dir) throws IOException {
        StringBuilder sb = new StringBuilder();
        try (var files = Files.list(dir)) {
            for (Path p : files.filter(f -> f.getFileName().toString().startsWith("cli-")).toList()) {
                String s = Files.readString(p, StandardCharsets.UTF_8);
                sb.append("== ").append(p.getFileName()).append('\n').append(s, Math.max(0, s.length() - 2000), s.length());
            }
        }
        return sb.toString();
    }
}
