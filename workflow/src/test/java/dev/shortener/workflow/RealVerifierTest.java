package dev.shortener.workflow;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.nio.file.Path;
import java.time.Duration;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * The same chain with Codex's real isolated verifier (bubblewrap + seccomp, no network).
 * Enabled when WORKFLOW_REAL_VERIFIER_ROOT points at a checkout containing
 * runner/verify-candidate (PR #6 today; the repository root once it merges).
 */
@SpringBootTest
@EnabledIfEnvironmentVariable(named = "WORKFLOW_DB_URL", matches = ".+")
@EnabledIfEnvironmentVariable(named = "WORKFLOW_REAL_VERIFIER_ROOT", matches = ".+")
class RealVerifierTest {
    @Autowired JdbcTemplate jdbc;
    @Autowired TransactionTemplate tx;
    @TempDir Path tmp;

    @Test
    void correctCandidateIsVerifiedInTheSandboxAndPromotedWrongOneIsRejected() throws Exception {
        World w = new World(jdbc, tx, tmp, 3);
        WorkflowSettings real = new WorkflowSettings(w.home, Path.of(System.getenv("WORKFLOW_REAL_VERIFIER_ROOT")).toAbsolutePath(),
                Set.of("codex"), Set.of("owner"), Duration.ofSeconds(30), Duration.ofSeconds(300), 1, true);
        ApprovalGate gate = new ApprovalGate(jdbc, tx, w.store, real);
        WorkflowEngine engine = w.engine(real, gate);

        UUID bad = w.submit(World.WRONG, "claude");
        assertEquals(State.REJECTED, engine.drive(bad), () -> String.valueOf(w.run(bad).failureReason()));
        String rejection = w.run(bad).failureReason();
        assertTrue(rejection != null && rejection.contains("incorrect result at case "), () -> String.valueOf(rejection));

        UUID good = w.submit(World.CORRECT, "claude");
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, engine.drive(good), () -> String.valueOf(w.run(good).failureReason()));
        assertEquals("verified", w.store.output(good, "test").path("verdict").asText());
        assertTrue(gate.decide(good, ApprovalGate.Role.TECHNICAL, "codex", ApprovalGate.Decision.APPROVE, w.binding(good)).accepted());
        assertTrue(gate.decide(good, ApprovalGate.Role.OWNER, "owner", ApprovalGate.Decision.APPROVE, w.binding(good)).accepted());
        assertEquals(State.PROMOTED, engine.drive(good));
    }
}
