package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Map;
import java.util.UUID;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * What a person can do to a run besides approving it: answer a clarification, re-plan,
 * stop safely, resume, and roll back a promotion. Each is one transaction on the locked
 * run row with an audit event; the database re-checks the transition.
 */
@Service
public class RunControl {
    public record Result(boolean accepted, String reason, State state) {}

    private final JdbcTemplate jdbc;
    private final TransactionTemplate tx;
    private final RunStore store;
    private final WorkflowSettings settings;
    private final ApprovalGate gate;

    public RunControl(JdbcTemplate jdbc, TransactionTemplate tx, RunStore store, WorkflowSettings settings, ApprovalGate gate) {
        this.jdbc = jdbc;
        this.tx = tx;
        this.store = store;
        this.settings = settings;
        this.gate = gate;
    }

    /** Records a person's answer. A different answer than before is a re-plan: dependent work re-runs, approvals go stale. */
    public Result clarify(UUID id, String rawActor, String answer) {
        String actor = Identity.normalize(rawActor);
        String refusal = ownerRefusal(actor);
        if (refusal != null) {
            return refused(id, actor, "CLARIFY_REFUSED", refusal);
        }
        return tx.execute(s -> {
            RunRecord run = store.lock(id);
            if (!run.spec().answers().contains(answer)) {
                return refusedInTx(run, actor, "CLARIFY_REFUSED", "answer must be one of " + run.spec().answers());
            }
            if (answer.equals(run.clarification())) {
                return new Result(true, "unchanged", run.state());
            }
            if (run.clarification() == null) {
                if (run.state() != State.AWAITING_CLARIFICATION && run.state() != State.EXECUTING && run.state() != State.STOPPED) {
                    return refusedInTx(run, actor, "CLARIFY_REFUSED", "run is " + run.state());
                }
                State to = run.state() == State.AWAITING_CLARIFICATION ? State.EXECUTING : run.state();
                RunStore.cas(jdbc.update("update workflow_run set clarification = ?, clarified_by = ?, state = ? where id = ? and version = ?",
                        answer, actor, to.name(), id, run.version()), id);
                store.event(id, actor, "CLARIFIED", run.state(), to, RunStore.map("answer", answer));
                return new Result(true, "answered", to);
            }
            if (run.stopRequested() || !run.state().replannable()) {
                return refusedInTx(run, actor, "CLARIFY_REFUSED", "run is " + run.state() + "; a changed answer needs a re-plannable run");
            }
            if (promoting(id)) {
                return refusedInTx(run, actor, "CLARIFY_REFUSED", "promotion is in progress");
            }
            replanRow(run, "clarification", answer, actor);
            store.event(id, actor, "CLARIFIED", run.state(), State.EXECUTING, RunStore.map("answer", answer, "previous",
                    run.clarification(), "replanned", true, "planRevision", run.planRevision() + 1));
            return new Result(true, "answer changed; re-planned to revision " + (run.planRevision() + 1), State.EXECUTING);
        });
    }

    /**
     * Starts a new plan revision. Optionally points one task at a different proposal
     * fixture ({@code params.override}); only tasks whose inputs change as a result re-run.
     */
    public Result replan(UUID id, String rawActor, String taskKey, Path fixture, String reason) {
        String actor = Identity.normalize(rawActor);
        String refusal = ownerRefusal(actor);
        if (refusal != null) {
            return refused(id, actor, "REPLAN_REFUSED", refusal);
        }
        return tx.execute(s -> {
            RunRecord run = store.lock(id);
            if (run.stopRequested() || !run.state().replannable()) {
                return refusedInTx(run, actor, "REPLAN_REFUSED", run.stopRequested() ? "resume after the stop settles" : "run is " + run.state());
            }
            if (promoting(id)) {
                return refusedInTx(run, actor, "REPLAN_REFUSED", "promotion is in progress");
            }
            Map<String, Object> detail = RunStore.map("reason", reason, "fromRevision", run.planRevision(),
                    "toRevision", run.planRevision() + 1);
            if (taskKey != null) {
                TaskRecord t;
                try {
                    t = store.task(id, taskKey);
                } catch (IllegalArgumentException e) {
                    return refusedInTx(run, actor, "REPLAN_REFUSED", "no task " + taskKey);
                }
                if (t.status() == TaskRecord.Status.SUPERSEDED) {
                    return refusedInTx(run, actor, "REPLAN_REFUSED", "task " + taskKey + " is superseded");
                }
                detail.put("task", taskKey);
                if (fixture != null) {
                    Path f = fixture.toAbsolutePath().normalize();
                    if (!t.kind().endsWith("-proposal") || !Files.isRegularFile(f)) {
                        return refusedInTx(run, actor, "REPLAN_REFUSED", "--fixture applies to an implementation task and must exist");
                    }
                    ObjectNode params = t.params().deepCopy();
                    params.putObject("override").put("fixture", f.toString()).put("fixtureSha256", sha(f));
                    jdbc.update("update task set params = ?::jsonb, using_fallback = false where run_id = ? and key = ?",
                            RunStore.json(params), id, taskKey);
                    detail.put("fixtureSha256", sha(f));
                }
                if (t.status() != TaskRecord.Status.RUNNING) {
                    jdbc.update("update task set status = 'PENDING', output = null, output_sha256 = null where run_id = ? and key = ?",
                            id, taskKey);
                }
            }
            replanRow(run, null, null, actor);
            store.event(id, actor, "REPLANNED", run.state(), State.EXECUTING, detail);
            return new Result(true, "re-planned to revision " + (run.planRevision() + 1), State.EXECUTING);
        });
    }

    /** Asks for a safe stop: running tasks finish and are recorded, nothing new starts. */
    public Result stop(UUID id, String rawActor, String reason) {
        String actor = Identity.normalize(rawActor);
        if (actor.isEmpty()) {
            return new Result(false, "actor identity is required", null);
        }
        return tx.execute(s -> {
            RunRecord run = store.lock(id);
            if (run.state() == State.AWAITING_CLARIFICATION) {
                RunStore.cas(jdbc.update("update workflow_run set state = 'STOPPED', stop_requested = true, stop_reason = ?"
                        + " where id = ? and version = ?", reason, id, run.version()), id);
                store.event(id, actor, "STOPPED", run.state(), State.STOPPED, RunStore.map("reason", reason));
                return new Result(true, "stopped", State.STOPPED);
            }
            if (run.state() != State.EXECUTING && run.state() != State.RECEIVED) {
                return refusedInTx(run, actor, "STOP_REFUSED", "run is " + run.state() + "; only a running run can be stopped");
            }
            jdbc.update("update workflow_run set stop_requested = true, stop_reason = ? where id = ?", reason, id);
            store.event(id, actor, "STOP_REQUESTED", run.state(), run.state(), RunStore.map("reason", reason));
            return new Result(true, "stop requested; the runner stops once running tasks finish", run.state());
        });
    }

    private String submitter(UUID id) {
        return jdbc.queryForObject("select (select detail ->> 'operator' from workflow_event"
                + " where run_id = ? and kind = 'RUN_CREATED' order by id limit 1)", String.class, id);
    }

    /**
     * The scenario and requirement are immutable. Retire this run before a new
     * connected brief is interpreted. Invalidate approval bindings and stop in
     * one transaction, leaving the original evidence and decisions in history.
     */
    public Result supersede(UUID id, ApprovalGate.Binding seen, String nextRequestSha256) {
        String operator = Identity.localOperator(id);
        String actor = operator == null ? "unknown" : "local-" + operator;
        return tx.execute(s -> {
            RunRecord run = store.lock(id);
            if (operator == null || !operator.equals(submitter(id)) || !run.demoMode() || !settings.demoMode()
                    || !run.spec().generated() || !SourceReview.required(run.spec())
                    || (run.state() != State.AWAITING_OWNER_APPROVAL && run.state() != State.APPROVED)
                    || run.stopRequested() || seen.difference(run) != null || !Digests.isDigest(nextRequestSha256)
                    || promoting(id) || jdbc.queryForObject("select exists(select 1 from task_attempt where run_id = ?"
                        + " and status = 'STARTED')", Boolean.class, id)) {
                return refusedInTx(run, actor, "SUPERSEDE_REFUSED", "a current, idle, reviewed source candidate is required");
            }
            replanRow(run, null, null, actor);
            RunStore.cas(jdbc.update("update workflow_run set state = 'STOPPED', stop_requested = true,"
                    + " stop_reason = 'source scope superseded' where id = ? and state = 'EXECUTING' and version = ?",
                    id, run.version() + 1), id);
            store.event(id, actor, "SOURCE_SUPERSEDED", run.state(), State.STOPPED,
                    RunStore.map("previous", seen, "nextRequestSha256", nextRequestSha256));
            return new Result(true, "source scope superseded", State.STOPPED);
        });
    }

    /** Only the submitting local account can renew a settled run's execution budget. */
    public Result resume(UUID id, String demoOwner, String reason) {
        String operator = Identity.localOperator(id);
        String actor = operator == null ? "unknown" : "local-" + operator;
        return tx.execute(s -> {
            RunRecord run = store.lock(id);
            // Use the original append-only creation event. Older runs without a binding stay stopped.
            String submittedBy = submitter(id);
            if (operator == null || !operator.equals(submittedBy) || run.demoMode() != settings.demoMode()) {
                return refusedInTx(run, actor, "RESUME_REFUSED", "resume requires the submitting local account and original mode");
            }
            if (jdbc.queryForObject("select exists(select 1 from workflow_event where run_id = ?"
                    + " and kind = 'SOURCE_SUPERSEDED')", Boolean.class, id)) {
                return refusedInTx(run, actor, "RESUME_REFUSED", "superseded scope requires a new source run");
            }
            String owner = Identity.normalize(demoOwner);
            if (run.demoMode()) {
                String refusal = ownerRefusal(owner);
                if (refusal != null) return refusedInTx(run, actor, "RESUME_REFUSED", refusal);
            } else if (demoOwner != null) {
                return refusedInTx(run, actor, "RESUME_REFUSED", "--as is only for demo resumes");
            }
            if (reason == null || reason.isBlank()) {
                return refusedInTx(run, actor, "RESUME_REFUSED", "resume requires a nonblank --reason");
            }
            if (run.state() != State.STOPPED || jdbc.queryForObject(
                    "select exists(select 1 from task_attempt where run_id = ? and status = 'STARTED')", Boolean.class, id)) {
                return refusedInTx(run, actor, "RESUME_REFUSED", "wait for STOPPED with no open attempts");
            }
            Map<String, Object> detail = RunStore.map("reason", reason.strip(), "stopReason", run.stopReason(),
                    "previousBudgetFrom", run.budgetFrom().toString(), "attemptsUsed", store.attemptsInBudget(run),
                    "attemptLimit", settings.runMaxAttempts(), "deadlineSeconds", settings.runDeadline().toSeconds());
            if (run.demoMode()) detail.put("demoOwner", owner);
            RunStore.cas(jdbc.update("update workflow_run set state = 'EXECUTING', stop_requested = false,"
                    + " stop_reason = null, failure_reason = null, budget_from = clock_timestamp() where id = ? and version = ?",
                    id, run.version()), id);
            detail.put("budgetFrom", store.lock(id).budgetFrom().toString());
            store.event(id, actor, "RESUMED", State.STOPPED, State.EXECUTING, detail);
            return new Result(true, "resumed with a fresh budget", State.EXECUTING);
        });
    }

    /**
     * Manual rollback is disabled (Codex re-review of c1f5ff2, blocker 4): it moved Git before its
     * transaction and could reverse a committed rollback after an ambiguous acknowledgement. The
     * automatic path (smoke failure) is fenced, receipted and restores only a last-known-good release.
     * The previous implementation stays below, unreachable, until it uses that protocol.
     */
    public Result rollback(UUID id, String rawActor, String reason) throws Exception {
        String actor = Identity.normalize(rawActor);
        if (!MANUAL_ROLLBACK_ENABLED) {
            return refused(id, actor.isEmpty() ? "unknown" : actor, "ROLLBACK_REFUSED",
                    "manual rollback is disabled until it uses the fenced, receipted protocol; smoke failures roll back automatically");
        }
        return manualRollback(id, actor, reason);
    }

    static final boolean MANUAL_ROLLBACK_ENABLED = false;

    private Result manualRollback(UUID id, String actor, String reason) throws Exception {
        String refusal = ownerRefusal(actor);
        if (refusal != null) {
            return refused(id, actor, "ROLLBACK_REFUSED", refusal);
        }
        RunRecord run = store.find(id).orElseThrow(() -> new IllegalArgumentException("no run " + id));
        if (run.state() != State.PROMOTED) {
            return refused(id, actor, "ROLLBACK_REFUSED", "run is " + run.state() + ", not PROMOTED");
        }
        if (store.task(id, "smoke").status() == TaskRecord.Status.RUNNING) {
            return refused(id, actor, "ROLLBACK_REFUSED", "the smoke check is running; it rolls back by itself on failure");
        }
        JsonNode release = store.output(id, "release");
        Path target = Path.of(release.path("target").asText());
        String main = Git.must(target, "rev-parse", "--verify", "refs/heads/main^{commit}");
        if (!main.equals(run.candidateCommit())) {
            return refused(id, actor, "ROLLBACK_REFUSED", "main no longer holds this run's candidate; roll back the later change first");
        }
        Git.must(target, "update-ref", "-m", "rollback workflow run " + id + " by " + actor, "refs/heads/main", run.baseCommit(),
                run.candidateCommit());
        try {
            return tx.execute(s -> {
                RunRecord locked = store.lock(id);
                jdbc.update("insert into rollback (run_id, actor, cause, reason, from_commit, to_commit) values (?, ?, 'MANUAL', ?, ?, ?)",
                        id, actor, reason, run.candidateCommit(), run.baseCommit());
                jdbc.update("update promotion set rolled_back_at = clock_timestamp() where run_id = ?", id);
                store.moveRun(locked, State.ROLLED_BACK, "rolled back by " + actor + ": " + reason, actor, "ROLLED_BACK",
                        RunStore.map("from", run.candidateCommit(), "to", run.baseCommit(), "cause", "MANUAL"));
                return new Result(true, "main restored to " + run.baseCommit(), State.ROLLED_BACK);
            });
        } catch (RuntimeException e) {
            // Could not record it: put main back so the ref and the record never disagree.
            Git.run(target, Map.of(), null, "update-ref", "refs/heads/main", run.candidateCommit(), run.baseCommit());
            throw e;
        }
    }

    private void replanRow(RunRecord run, String column, String value, String actor) {
        String set = column == null ? "" : column + " = ?, clarified_by = ?, ";
        Object[] args = column == null
                ? new Object[] {run.id(), run.version()}
                : new Object[] {value, actor, run.id(), run.version()};
        RunStore.cas(jdbc.update("update workflow_run set " + set + "plan_revision = plan_revision + 1, state = 'EXECUTING',"
                + " patch_sha256 = null, candidate_sha256 = null, evidence_sha256 = null, base_commit = null, candidate_commit = null,"
                + " failure_reason = null where id = ? and version = ?",
                args), run.id());
    }

    private boolean promoting(UUID id) {
        return jdbc.queryForObject("select count(*) from task where run_id = ? and key = 'promote' and status = 'RUNNING'",
                Integer.class, id) > 0;
    }

    private String ownerRefusal(String actor) {
        if (actor.isEmpty()) {
            return "actor identity is required";
        }
        if (!settings.owners().contains(actor) || !gate.authorized(actor, ApprovalGate.Role.OWNER)) {
            return actor + " is not an authorized owner";
        }
        return null;
    }

    private Result refused(UUID id, String actor, String kind, String reason) {
        State state = store.find(id).map(RunRecord::state).orElse(null);
        store.event(id, actor.isEmpty() ? "unknown" : actor, kind, state, state, RunStore.map("reason", reason));
        return new Result(false, reason, state);
    }

    private Result refusedInTx(RunRecord run, String actor, String kind, String reason) {
        store.event(run.id(), actor, kind, run.state(), run.state(), RunStore.map("reason", reason));
        return new Result(false, reason, run.state());
    }

    private static String sha(Path f) {
        try {
            return Digests.sha256(f);
        } catch (java.io.IOException e) {
            return null;
        }
    }
}
