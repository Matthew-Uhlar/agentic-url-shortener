package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.io.IOException;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.dao.DataAccessException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * The two ordered approvals, enforced in code (and again by the database triggers).
 *
 * <ul>
 *   <li>Order: the technical review (Codex) is accepted only while the run awaits it;
 *       the owner approval only after a matching technical approval. Anything
 *       earlier is refused as early.</li>
 *   <li>Authority: each role has its own configured allow-list; no identity is in both.</li>
 *   <li>Self-approval: the worker that authored the candidate can never approve it, and
 *       the owner cannot be the technical reviewer.</li>
 *   <li>Binding: an approval names the requirement, patch, candidate and evidence digests
 *       and the candidate commit it reviewed. If any differs from the run's, it is stale
 *       and refused. The evidence file and staged blob are re-hashed at decision time.</li>
 * </ul>
 *
 * Refusals are written to the audit trail; they never change the run.
 */
@Service
public class ApprovalGate {
    public enum Role { TECHNICAL, OWNER }

    public enum Decision { APPROVE, REJECT }

    /** The digests and plan revision a reviewer saw. All must match the run exactly. */
    public record Binding(String requirementSha256, String patchSha256, String candidateSha256,
                          String evidenceSha256, String candidateCommit, int planRevision) {
        String difference(RunRecord run) {
            if (run.planRevision() != planRevision) return "plan revision differs (re-planned since review)";
            if (run.candidateSha256() == null) return "nothing is bound for review";
            if (!java.util.Objects.equals(run.requirementSha256(), requirementSha256)) return "requirement digest differs";
            if (!java.util.Objects.equals(run.patchSha256(), patchSha256)) return "patch digest differs";
            if (!java.util.Objects.equals(run.candidateSha256(), candidateSha256)) return "candidate digest differs";
            if (!java.util.Objects.equals(run.evidenceSha256(), evidenceSha256)) return "evidence digest differs";
            if (!java.util.Objects.equals(run.candidateCommit(), candidateCommit)) return "candidate commit differs";
            return null;
        }
    }

    public record Result(boolean accepted, String reason, State state) {}

    private final JdbcTemplate jdbc;
    private final TransactionTemplate tx;
    private final RunStore store;
    private final WorkflowSettings settings;

    public ApprovalGate(JdbcTemplate jdbc, TransactionTemplate tx, RunStore store, WorkflowSettings settings) {
        this.jdbc = jdbc;
        this.tx = tx;
        this.store = store;
        this.settings = settings;
    }

    public Result decide(UUID runId, Role role, String rawApprover, Decision decision, Binding seen) {
        return decide(runId, role, rawApprover, decision, seen, null);
    }

    public Result decide(UUID runId, Role role, String rawApprover, Decision decision, Binding seen, String signature) {
        String approver = Identity.normalize(rawApprover);
        Result result;
        try {
            result = tx.execute(s -> {
                RunRecord run = store.lock(runId);
                String refusal = refusal(run, role, approver, seen);
                boolean signed = SourceReview.required(run.spec());
                String provenance = signed ? SourceReview.PREFIX + signature : "typed-demo";
                if (refusal == null && signed && !SourceReview.valid(run, role.name(), approver, decision.name(), provenance)) {
                    refusal = "a valid signature from the assigned reviewer is required";
                }
                if (refusal != null) {
                    s.setRollbackOnly();
                    return new Result(false, refusal, run.state());
                }
                jdbc.update("insert into approval (run_id, role, approver, decision, requirement_sha256, patch_sha256,"
                        + " candidate_sha256, evidence_sha256, candidate_commit, plan_revision, provenance) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        runId, role.name(), approver, decision.name(), seen.requirementSha256(), seen.patchSha256(),
                        seen.candidateSha256(), seen.evidenceSha256(), seen.candidateCommit(), seen.planRevision(), provenance);
                State to = decision == Decision.REJECT ? State.REJECTED
                        : role == Role.TECHNICAL ? State.AWAITING_OWNER_APPROVAL : State.APPROVED;
                int n = jdbc.update("update workflow_run set state = ?, failure_reason = ? where id = ? and state = ? and version = ?",
                        to.name(), decision == Decision.REJECT ? role.name().toLowerCase() + " review rejected by " + approver : null,
                        runId, run.state().name(), run.version());
                if (n != 1) {
                    throw new RunStore.StaleStateException(runId, run.state(), null);
                }
                store.event(runId, approver, role.name() + "_" + decision.name(), run.state(), to, Map.of("binding", seen));
                return new Result(true, decision == Decision.REJECT ? "rejected" : "approved", to);
            });
        } catch (DataAccessException | RunStore.StaleStateException e) {
            // The database refused it (for example a concurrent duplicate approval) or the run moved.
            result = new Result(false, "refused by the database: " + rootMessage(e), store.find(runId).map(RunRecord::state).orElse(null));
        }
        if (!result.accepted()) {
            store.event(runId, approver.isEmpty() ? "unknown" : approver, "APPROVAL_REFUSED", result.state(), result.state(),
                    RunStore.map("role", role.name(), "decision", decision.name(), "reason", result.reason()));
        }
        return result;
    }

    /** Returns why this approval must be refused, or null if it may be recorded. */
    String refusal(RunRecord run, Role role, String approver, Binding seen) {
        if (!settings.demoMode() || !run.demoMode()) {
            return "Typed approvals are available only for local demo runs. Normal runs require verified reviews.";
        }
        if (approver.isEmpty()) {
            return "approver identity is required";
        }
        if (person(approver).equals(person(run.worker()))) {
            return "self-approval: " + approver + " authored this candidate"
                    + (approver.equals(run.worker()) ? "" : " (as " + run.worker() + ")");
        }
        var allowed = role == Role.TECHNICAL ? settings.technicalReviewers() : settings.owners();
        if (!allowed.contains(approver) || !authorized(approver, role)) {
            return approver + " is not authorized for the " + role.name().toLowerCase() + " approval";
        }
        State needed = role == Role.TECHNICAL ? State.AWAITING_TECHNICAL_REVIEW : State.AWAITING_OWNER_APPROVAL;
        if (run.state() != needed) {
            boolean early = run.state().approvalOrder() < needed.approvalOrder();
            return (early ? "early: " : "out of order: ") + "run is " + run.state() + ", " + role.name().toLowerCase()
                    + " approval needs " + needed;
        }
        if (role == Role.OWNER) {
            List<String> tech = jdbc.queryForList("select approver from approval where run_id = ? and role = 'TECHNICAL'"
                    + " and decision = 'APPROVE' and plan_revision = ?", String.class, run.id(), run.planRevision());
            if (tech.isEmpty()) {
                return "early: no technical approval recorded";
            }
            if (tech.stream().map(this::person).anyMatch(person(approver)::equals)) {
                return "self-approval: the owner approval cannot come from the technical reviewer";
            }
        }
        String stale = staleness(run, seen);
        if (stale != null) {
            return "stale: " + stale;
        }
        return null;
    }

    /**
     * The database's own allow-list (authorized_approver), maintained only by reviewed migrations.
     * Only an identity that is not retired may record a new approval.
     */
    boolean authorized(String approver, Role role) {
        return jdbc.queryForObject("select count(*) from authorized_approver where approver = ? and role = ? and retired_at is null",
                Integer.class, approver, role.name()) == 1;
    }

    /**
     * The person behind an identity label (V4's identity_alias): a renamed identity and its
     * successor are the same person, so self-approval and role separation compare this.
     */
    String person(String label) {
        return jdbc.queryForObject("select person_of(?)", String.class, label);
    }

    /** Compares what the reviewer saw with the run, and re-hashes the evidence on disk. */
    String staleness(RunRecord run, Binding seen) {
        if (seen == null) {
            return "no digests given";
        }
        String different = seen.difference(run);
        return different == null ? evidenceOnDisk(run) : different;
    }

    /** Null when the evidence manifest, the receipt and every committed file still hash to the bound digests. */
    String evidenceOnDisk(RunRecord run) {
        try {
            JsonNode release = store.output(run.id(), "release");
            Path manifest = Path.of(release.path("manifestPath").asText());
            JsonNode boundManifest = ReleaseEvidence.boundJson(manifest, run.evidenceSha256(), "evidence manifest");
            Path receipt = Path.of(release.path("receiptPath").asText());
            JsonNode boundReceipt = ReleaseEvidence.boundJson(receipt, release.path("receiptSha256").asText(), "verifier receipt");
            String problem = ReleaseEvidence.supportingProblem(boundManifest, boundReceipt, run.spec(), run.clarification());
            if (problem != null) return problem;
            Path target = Path.of(release.path("target").asText());
            for (var it = release.path("admittedFiles").fields(); it.hasNext(); ) {
                var e = it.next();
                byte[] blob = Git.blob(target, run.candidateCommit() + ":" + e.getKey());
                if (blob == null || !Digests.sha256(blob).equals(e.getValue().asText())) {
                    return "staged " + e.getKey() + " no longer matches the bound digest";
                }
            }
            return null;
        } catch (ReleaseEvidence.BindingException e) {
            return e.getMessage();
        } catch (IOException | InterruptedException | IllegalArgumentException e) {
            return "evidence could not be re-checked: " + e.getClass().getSimpleName();
        }
    }

    private static String rootMessage(Throwable e) {
        Throwable t = e;
        while (t.getCause() != null) {
            t = t.getCause();
        }
        String m = String.valueOf(t.getMessage());
        int nl = m.indexOf('\n');
        return nl > 0 ? m.substring(0, nl) : m;
    }
}
