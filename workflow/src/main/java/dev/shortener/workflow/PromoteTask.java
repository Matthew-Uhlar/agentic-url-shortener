package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;

/**
 * Promotion: moves the target's main to the approved candidate with an atomic
 * compare-and-swap ({@code git update-ref main <candidate> <base>}) after re-checking both
 * approvals for this plan revision and re-hashing the evidence. The move and its operation
 * receipt (TARGET_REF_UPDATED) commit together under the run lock. After a crash the receipt
 * decides: a recorded move is never repeated, even if main has moved again since (reported);
 * main holding the candidate without a receipt is reconciled; anything else fails as stale.
 * Only one promotion per target is in flight until its smoke check settles. The promotion row is written by {@link RunStore} with the PROMOTED state.
 */
@Component
class PromoteTask implements TaskHandler {
    static final String TARGET_REF = "refs/heads/main";

    private final WorkflowSettings settings;
    private final ApprovalGate gate;
    private final JdbcTemplate jdbc;
    private final RunStore store;

    PromoteTask(WorkflowSettings settings, ApprovalGate gate, JdbcTemplate jdbc, RunStore store) {
        this.settings = settings;
        this.gate = gate;
        this.jdbc = jdbc;
        this.store = store;
    }

    @Override
    public String kind() {
        return "promote";
    }

    @Override
    public boolean pure() {
        return false;
    }

    @Override
    public TaskOutcome run(TaskContext ctx) throws Exception {
        RunRecord run = ctx.run();
        if (!ctx.recovering() && (!settings.demoMode() || !run.demoMode())) {
            return new TaskOutcome.Failed("normal promotion requires verified reviews");
        }
        JsonNode release = ctx.dep("release");
        Path target = Path.of(release.path("target").asText());
        TargetOperation move = new TargetOperation(target, run, TargetOperation.Kind.PROMOTE,
                run.baseCommit(), run.candidateCommit());
        String current = Git.must(target, "rev-parse", "--verify", TARGET_REF + "^{commit}");
        Map<String, Object> out = RunStore.map("targetRef", TARGET_REF, "previousCommit", run.baseCommit(),
                "candidateCommit", run.candidateCommit(), "candidateSha256", run.candidateSha256(),
                "evidenceSha256", run.evidenceSha256(), "target", target.toString());
        String authorityProblem = approvalProblem(run);
        String problem = authorityProblem == null ? gate.evidenceOnDisk(run) : authorityProblem;
        // The operation receipt decides whether this run already moved the ref, not the ref's current
        // value: a later change may have moved it again (Codex re-review of c1f5ff2, blocker 4).
        boolean recorded = store.recordedRefMove(run.id(), "TARGET_REF_UPDATED", run.candidateCommit());
        if (move.applied()) {
            out.put("reconciled", ctx.recovering());
            store.event(run.id(), "workflow", "PROMOTION_ALREADY_APPLIED", run.state(), run.state(),
                    RunStore.map("attempt", ctx.attempt(), "receipt", recorded, "currentMain", current));
            if (!current.equals(run.candidateCommit())) {
                // Recorded but no longer at the tip: never moved twice, and the later move is reported.
                out.put("mainMovedSince", current);
                store.event(run.id(), "workflow", "TARGET_MOVED_AFTER_PROMOTION", run.state(), run.state(),
                        RunStore.map("candidateCommit", run.candidateCommit(), "currentMain", current));
            }
            if (!recorded) {
                // The Git markers survived a lost database transaction. Restore its record under the lease.
                store.fencedRefMove(run.id(), ctx.leaseToken(), move::apply, "TARGET_REF_UPDATED", run.state(),
                        RunStore.map("ref", TARGET_REF, "from", run.baseCommit(), "to", run.candidateCommit(), "reconciled", true));
            }
            if (problem != null) {
                out.put("integrityIncident", problem);
                if (authorityProblem != null) {
                    out.put("observedMain", current);
                    out.put("planRevision", run.planRevision());
                    return new TaskOutcome.ReconciliationRequired(
                            "Reconciliation required: target move recorded; " + authorityProblem, out);
                }
                store.event(run.id(), "workflow", "PROMOTION_INTEGRITY_INCIDENT", run.state(), run.state(),
                        Map.of("attempt", ctx.attempt(), "problem", problem));
                // Record the proven historical move. The database still checks the approval pair.
            }
            return new TaskOutcome.Success(out);
        }
        if (recorded) {
            return new TaskOutcome.Failed("promotion receipt lacks matching Git operation markers");
        }
        if (problem != null) {
            return new TaskOutcome.Failed(problem);
        }
        if (!current.equals(run.baseCommit())) {
            return new TaskOutcome.Failed("stale: " + TARGET_REF + " moved since the base was bound; re-plan against the new base");
        }
        store.fencedRefMove(run.id(), ctx.leaseToken(), move::apply,
                "TARGET_REF_UPDATED", run.state(), Map.of("ref", TARGET_REF, "from", run.baseCommit(), "to", run.candidateCommit()));
        out.put("reconciled", false);
        return new TaskOutcome.Success(out);
    }

    /** Why the recorded approvals no longer allow this promotion, or null. */
    private String approvalProblem(RunRecord run) {
        if (!settings.demoMode() || !run.demoMode()) return "normal promotion requires verified reviews";
        List<Map<String, Object>> approvals = jdbc.queryForList("""
                select approval_authority(t) as tech, approval_authority(o) as owner,
                       t.approver as ta, o.approver as oa, t.provenance as tp, o.provenance as op from workflow_run r
                join approval t on t.run_id = r.id join approval o on o.run_id = r.id
                where r.id = ? and ordered_approvals(t, o, r)
                """, run.id());
        if (approvals.size() != 1) return "promotion requires two ordered, authorized approvals from independent people";
        var pair = approvals.get(0);
        if (SourceReview.required(run.spec())
                && (!SourceReview.valid(run, "TECHNICAL", (String) pair.get("ta"), "APPROVE", (String) pair.get("tp"))
                    || !SourceReview.valid(run, "OWNER", (String) pair.get("oa"), "APPROVE", (String) pair.get("op")))) {
            return "the source approval signatures no longer match this release";
        }
        if (!settings.technicalReviewers().contains(pair.get("tech")) || !settings.owners().contains(pair.get("owner"))) {
            return "approval is not authorized by the current configuration";
        }
        return null;
    }
}
