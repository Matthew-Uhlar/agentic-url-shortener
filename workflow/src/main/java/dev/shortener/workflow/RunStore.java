package dev.shortener.workflow;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.SerializationFeature;
import java.nio.charset.StandardCharsets;
import java.sql.Array;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import java.util.function.Predicate;
import java.util.function.Supplier;
import org.springframework.dao.DataAccessException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * All reads and writes of workflow state. Every change to a run or a task happens in a
 * transaction that first locks the run row and checks the caller's lease, together with
 * its audit event, so a crash leaves either the old state or the new one.
 */
@Repository
public class RunStore {
    static final ObjectMapper JSON = new ObjectMapper().configure(SerializationFeature.ORDER_MAP_ENTRIES_BY_KEYS, true);

    private final JdbcTemplate jdbc;
    private final TransactionTemplate tx;
    private final TransactionTemplate readSnapshot;
    private final boolean demoMode;
    private final int maxAttempts;

    private final java.nio.file.Path home;

    public RunStore(JdbcTemplate jdbc, TransactionTemplate tx, WorkflowSettings settings) {
        this.demoMode = settings.demoMode();
        this.home = settings.home();
        this.maxAttempts = settings.maxBlockedAttempts();
        this.jdbc = jdbc;
        this.tx = tx;
        this.readSnapshot = new TransactionTemplate(tx.getTransactionManager());
        this.readSnapshot.setIsolationLevel(TransactionDefinition.ISOLATION_REPEATABLE_READ);
        this.readSnapshot.setReadOnly(true);
    }

    /** Reads of a projection share one PostgreSQL snapshot, even during a concurrent replan. */
    <T> T readSnapshot(Supplier<T> reader) {
        return readSnapshot.execute(status -> reader.get());
    }

    /** A started task attempt. */
    public record Start(String key, int attempt, boolean recovering, String handler, String inputSha256, int planRevision) {}

    /** The result of a reconcile pass: what may start now. */
    public record Plan(RunRecord run, List<TaskRecord> tasks, List<String> ready) {}

    // ---------------------------------------------------------------- runs

    public UUID create(Scenario scenario, String requirementText, String actor) {
        UUID id = UUID.randomUUID();
        String sha = Digests.sha256(requirementText.getBytes(StandardCharsets.UTF_8));
        String fixture = scenario.dir() == null ? scenario.replaySource(null).toString() : scenario.dir().toString();
        tx.executeWithoutResult(s -> {
            jdbc.update("insert into workflow_run (id, scenario, requirement_text, requirement_sha256, fixture_path, worker, demo_mode,"
                    + " scenario_dir, scenario_spec) values (?, ?, ?, ?, ?, ?, ?, ?, ?::jsonb)", id, scenario.id(), requirementText, sha,
                    fixture, scenario.worker(), demoMode, scenario.dir() == null ? null : scenario.dir().toString(), scenario.json());
            insertTasks(id, TaskGraph.seed(scenario), 1);
            event(id, actor, "RUN_CREATED", null, State.RECEIVED, map("requirementSha256", sha, "worker", scenario.worker(),
                    "demoMode", demoMode, "operator", Identity.localOperator(id), "scenario", scenario.summary()));
        });
        return id;
    }

    public Optional<RunRecord> find(UUID id) {
        return jdbc.query("select * from workflow_run where id = ?", RUN, id).stream().findFirst();
    }

    /** Runs a runner should pick up: work to do and no live lease. */
    public List<UUID> resumable() {
        return jdbc.queryForList("select r.id from workflow_run r where (r.state in ('RECEIVED', 'EXECUTING', 'APPROVED')"
                + " or (r.state = 'PROMOTED' and exists (select 1 from task t where t.run_id = r.id and t.key = 'smoke'"
                + " and t.status in ('PENDING', 'RUNNING'))))"
                + " and (r.lease_until is null or r.lease_until < now()) and r.demo_mode = ? order by r.created_at", UUID.class, demoMode);
    }

    /**
     * Bound waits for database-only transactions, including a runner suspended while it
     * holds the run row. Respect shorter operator limits and reset on commit or rollback.
     * Do not apply this idle timeout to fencedRefMove: its lock must span the Git effect.
     */
    private void boundDatabaseWork() {
        jdbc.execute("""
                select
                  case when current_setting('idle_in_transaction_session_timeout')::interval
                                 not between interval '1 millisecond' and interval '5 seconds'
                       then set_config('idle_in_transaction_session_timeout', '5s', true) end,
                  case when current_setting('lock_timeout')::interval
                                 not between interval '1 millisecond' and interval '10 seconds'
                       then set_config('lock_timeout', '10s', true) end
                """);
    }

    /** Takes or renews the lease. A busy fence is never permission to take over. */
    public boolean claim(UUID id, String owner, Duration lease) {
        try {
            return Boolean.TRUE.equals(tx.execute(s -> {
                boundDatabaseWork();
                // A takeover can wait longer than a short lease. Start its clock only
                // after locking the eligible row, so it starts with the full interval.
                return jdbc.update("""
                        with eligible as materialized (
                            select id from workflow_run where id = ? and demo_mode = ?
                              and (lease_owner = ? or lease_until is null or lease_until < clock_timestamp())
                            for update
                        )
                        update workflow_run r
                        set lease_owner = ?, lease_until = clock_timestamp() + make_interval(secs => ?)
                        from eligible where r.id = eligible.id
                        """, id, demoMode, owner, owner, (double) lease.toSeconds()) == 1;
            }));
        } catch (DataAccessException failure) {
            // PostgreSQL lock_not_available is not always translated by Spring.
            if (failure.getRootCause() instanceof SQLException sql && "55P03".equals(sql.getSQLState())) {
                return false;
            }
            throw failure;
        }
    }

    /** Extend a heartbeat only while its original claim is still live. */
    void renew(UUID id, String owner, Duration lease) {
        // Read the deadline under the row lock. The callback may wait behind a ref move or release.
        jdbc.update("""
                with held as materialized (
                    select id, lease_until from workflow_run
                    where id = ? and demo_mode = ? and lease_owner = ? for update
                )
                update workflow_run r set lease_until = clock_timestamp() + make_interval(secs => ?)
                from held where r.id = held.id and held.lease_until > clock_timestamp()
                """, id, demoMode, owner, (double) lease.toSeconds());
    }

    public void release(UUID id, String owner) {
        jdbc.update("update workflow_run set lease_owner = null, lease_until = null where id = ? and lease_owner = ?", id, owner);
    }

    /** Moves the run under the caller's lease (engine use). */
    public void move(UUID id, String owner, State from, State to, String reason, String kind) {
        tx.executeWithoutResult(s -> {
            RunRecord run = lockOwned(id, owner);
            if (run.state() != from) {
                throw new StaleStateException(id, from, run.state());
            }
            moveRun(run, to, reason, owner, kind, Map.of());
        });
    }

    /** Asks for a safe stop: no new task starts; the run is STOPPED once none is running. */
    public void requestStop(UUID id, String actor, String reason) {
        tx.executeWithoutResult(s -> {
            RunRecord run = lock(id);
            jdbc.update("update workflow_run set stop_requested = true, stop_reason = ? where id = ?", reason, id);
            event(id, actor, "STOP_REQUESTED", run.state(), run.state(), map("reason", reason));
        });
    }

    // ---------------------------------------------------------------- tasks

    public List<TaskRecord> tasks(UUID id) {
        return jdbc.query("select * from task where run_id = ? order by seq", TASK, id);
    }

    /**
     * One reconcile pass, in topological order: a succeeded task whose input digest no
     * longer matches (an upstream output changed) goes back to PENDING; a pending pure
     * task whose input digest matches an earlier success reuses it; the rest whose
     * dependencies are current are ready.
     */
    public Plan reconcile(UUID id, String owner, Predicate<String> pure) {
        return reconcile(id, owner, pure, null);
    }

    Plan reconcile(UUID id, String owner, Predicate<String> pure, ApprovalGate.Binding expectedPromotion) {
        return tx.execute(s -> {
            RunRecord run = lockOwned(id, owner);
            verifyPromotionBinding(run, expectedPromotion);
            List<TaskRecord> all = tasks(id);
            Map<String, TaskRecord> byKey = new HashMap<>();
            all.forEach(t -> byKey.put(t.key(), t));
            List<String> ready = new ArrayList<>();
            for (TaskRecord t0 : TaskGraph.order(all)) {
                TaskRecord t = byKey.get(t0.key());
                if (t.status() == TaskRecord.Status.RUNNING) {
                    continue;
                }
                String expected = TaskGraph.inputSha(t, byKey, run);
                boolean changed = expected == null || !expected.equals(t.inputSha256());
                if (t.status() == TaskRecord.Status.SUCCEEDED && changed) {
                    t = reset(run, t, expected == null ? "an upstream task is no longer current" : "its inputs changed", owner);
                } else if (t.status() == TaskRecord.Status.FAILED && changed) {
                    t = reset(run, t, "its inputs changed since it failed", owner);
                } else if (t.status() == TaskRecord.Status.WAITING && run.clarification() != null) {
                    t = reset(run, t, "a person answered", owner);
                }
                byKey.put(t.key(), t);
                if (t.status() != TaskRecord.Status.PENDING || expected == null || t.runsIn() != run.state()) {
                    continue;
                }
                TaskRecord reused = pure.test(t.handler()) ? reuse(run, t, expected, owner) : null;
                if (reused != null) {
                    byKey.put(t.key(), reused);
                } else {
                    ready.add(t.key());
                }
            }
            return new Plan(lockOwned(id, owner), tasks(id), ready);
        });
    }

    private TaskRecord reset(RunRecord run, TaskRecord t, String reason, String owner) {
        jdbc.update("update task set status = 'PENDING', output = null, output_sha256 = null where run_id = ? and key = ?",
                run.id(), t.key());
        event(run.id(), owner, "TASK_INVALIDATED", run.state(), run.state(),
                map("task", t.key(), "was", t.status().name(), "reason", reason));
        return task(run.id(), t.key());
    }

    private TaskRecord reuse(RunRecord run, TaskRecord t, String input, String owner) {
        List<Map<String, Object>> hit = jdbc.queryForList("select attempt, output::text as output, output_sha256 from task_attempt"
                + " where run_id = ? and key = ? and status = 'SUCCEEDED' and input_sha256 = ? order by attempt desc limit 1",
                run.id(), t.key(), input);
        if (hit.isEmpty()) {
            return null;
        }
        Map<String, Object> h = hit.get(0);
        jdbc.update("update task set status = 'SUCCEEDED', output = ?::jsonb, output_sha256 = ?, input_sha256 = ?, plan_revision = ?"
                + " where run_id = ? and key = ?", h.get("output"), h.get("output_sha256"), input, run.planRevision(), run.id(), t.key());
        event(run.id(), owner, "TASK_REUSED", run.state(), run.state(),
                map("task", t.key(), "attempt", h.get("attempt"), "inputSha256", input, "outputSha256", h.get("output_sha256")));
        if (t.key().equals("plan")) {
            expand(run, readTree((String) h.get("output")), owner);
        }
        return task(run.id(), t.key());
    }

    /**
     * Records the intent to run a task before its side effect. If the latest attempt is
     * still STARTED for the same input, a previous runner died inside it: that attempt is
     * resumed ({@code recovering}) so the handler can reconcile what was already done.
     * Returns null when the task is no longer startable.
     */
    public Start begin(UUID id, String key, String owner, int runMaxAttempts) {
        return begin(id, key, owner, runMaxAttempts, null);
    }

    Start begin(UUID id, String key, String owner, int runMaxAttempts, ApprovalGate.Binding expectedPromotion) {
        return tx.execute(s -> {
            RunRecord run = lockOwned(id, owner);
            // Compare under the same row lock that reserves the target and records STARTED.
            // A concurrent replan must win before this comparison or wait until promotion is recorded.
            verifyPromotionBinding(run, expectedPromotion);
            Map<String, TaskRecord> byKey = new HashMap<>();
            tasks(id).forEach(t -> byKey.put(t.key(), t));
            TaskRecord t = byKey.get(key);
            String input = t == null ? null : TaskGraph.inputSha(t, byKey, run);
            if (t == null || input == null || run.state() != t.runsIn()
                    || (t.status() != TaskRecord.Status.PENDING && t.status() != TaskRecord.Status.RUNNING)
                    || (run.stopRequested() && run.state() == State.EXECUTING && t.status() == TaskRecord.Status.PENDING)) {
                return null;
            }
            // Replan locks this same run. Reserving and recording STARTED must commit together.
            if ("promote".equals(key) && !reserveTarget(byKey.get("release").output().path("target").asText(), id, owner)) {
                return null;
            }
            if (t.status() == TaskRecord.Status.PENDING && run.state() == State.EXECUTING && attemptsInBudget(run) >= runMaxAttempts) {
                // The budget is reserved here, under the run lock, so a wide fan-out cannot overshoot it.
                jdbc.update("update workflow_run set stop_requested = true, stop_reason = ? where id = ?",
                        "budget: " + runMaxAttempts + " task attempts used", id);
                event(id, owner, "BUDGET_EXHAUSTED", run.state(), run.state(), map("attempts", runMaxAttempts));
                return null;
            }
            Map<String, Object> last = jdbc.queryForList("select attempt, status, plan_revision, input_sha256 from task_attempt"
                    + " where run_id = ? and key = ? order by attempt desc limit 1", id, key).stream().findFirst().orElse(null);
            if (last != null && "STARTED".equals(last.get("status"))) {
                int n = (Integer) last.get("attempt");
                if (input.equals(last.get("input_sha256")) && run.planRevision() == (Integer) last.get("plan_revision")) {
                    jdbc.update("update task_attempt set recovered = true where run_id = ? and key = ? and attempt = ?", id, key, n);
                    jdbc.update("update task set status = 'RUNNING' where run_id = ? and key = ?", id, key);
                    event(id, owner, "TASK_RECOVERING", run.state(), run.state(), map("task", key, "attempt", n));
                    return new Start(key, n, true, t.handler(), input, run.planRevision());
                }
                jdbc.update("update task_attempt set status = 'ABANDONED', reason = 'inputs changed while it ran', finished_at = clock_timestamp()"
                        + " where run_id = ? and key = ? and attempt = ?", id, key, n);
            }
            int n = last == null ? 1 : (Integer) last.get("attempt") + 1;
            jdbc.update("insert into task_attempt (run_id, key, attempt, plan_revision, handler, input_sha256, status)"
                    + " values (?, ?, ?, ?, ?, ?, 'STARTED')", id, key, n, run.planRevision(), t.handler(), input);
            jdbc.update("update task set status = 'RUNNING' where run_id = ? and key = ?", id, key);
            event(id, owner, "TASK_STARTED", run.state(), run.state(),
                    map("task", key, "attempt", n, "handler", t.handler(), "inputSha256", input, "planRevision", run.planRevision()));
            return new Start(key, n, false, t.handler(), input, run.planRevision());
        });
    }

    /** Closes a task attempt and applies its outcome to the task and the run, atomically. */
    public void finish(UUID id, Start start, String owner, TaskOutcome outcome) {
        tx.executeWithoutResult(s -> {
            RunRecord run = lockOwned(id, owner);
            TaskRecord t = jdbc.query("select * from task where run_id = ? and key = ? for update", TASK, id, start.key()).get(0);
            String status = switch (outcome) {
                case TaskOutcome.Success x -> "SUCCEEDED";
                case TaskOutcome.Rejected x -> "REJECTED";
                case TaskOutcome.Blocked x -> "BLOCKED";
                case TaskOutcome.Unavailable x -> "UNAVAILABLE";
                case TaskOutcome.Failed x -> "FAILED";
                case TaskOutcome.ReconciliationRequired x -> "FAILED";
                case TaskOutcome.Waiting x -> "WAITING";
                case TaskOutcome.RolledBack x -> "FAILED";
            };
            Map<String, Object> output = switch (outcome) {
                case TaskOutcome.Success x -> x.output();
                case TaskOutcome.Rejected x -> x.output();
                case TaskOutcome.RolledBack x -> x.output();
                case TaskOutcome.ReconciliationRequired x -> x.output();
                default -> Map.of();
            };
            String reason = reason(outcome);
            String out = json(output);
            int closed = jdbc.update("update task_attempt set status = ?, output = ?::jsonb, output_sha256 = ?, reason = ?,"
                    + " finished_at = clock_timestamp() where run_id = ? and key = ? and attempt = ? and status = 'STARTED'",
                    status, out, sha(out), reason, id, start.key(), start.attempt());
            if (closed != 1) {
                throw new IllegalStateException("attempt " + start + " of run " + id + " was not open");
            }
            if (run.planRevision() != start.planRevision() || t.status() != TaskRecord.Status.RUNNING || run.state() != t.runsIn()) {
                if (t.status() == TaskRecord.Status.RUNNING) {
                    jdbc.update("update task set status = 'PENDING' where run_id = ? and key = ?", id, start.key());
                }
                event(id, owner, "TASK_RESULT_DISCARDED", run.state(), run.state(), map("task", start.key(), "attempt", start.attempt(),
                        "outcome", status, "reason", "the run moved on (re-plan, stop or a decision) while the task ran"));
                return;
            }
            Map<String, Object> detail = map("task", start.key(), "attempt", start.attempt(), "handler", start.handler(), "outcome", status);
            switch (outcome) {
                case TaskOutcome.Success ok -> {
                    jdbc.update("update task set status = 'SUCCEEDED', output = ?::jsonb, output_sha256 = ?, input_sha256 = ?,"
                            + " plan_revision = ? where run_id = ? and key = ?", out, sha(out), start.inputSha256(), run.planRevision(),
                            id, start.key());
                    detail.put("outputSha256", sha(out));
                    event(id, owner, "TASK_SUCCEEDED", run.state(), run.state(), detail);
                    afterSuccess(run, start.key(), ok, owner);
                }
                case TaskOutcome.Waiting w -> {
                    jdbc.update("update task set status = 'WAITING' where run_id = ? and key = ?", id, start.key());
                    event(id, owner, "TASK_WAITING", run.state(), run.state(), with(detail, "reason", w.reason()));
                }
                case TaskOutcome.Rejected r -> {
                    failTask(id, start.key());
                    moveRun(run, State.REJECTED, start.key() + ": " + r.reason(), owner, "TASK_REJECTED", detail);
                }
                case TaskOutcome.Failed f -> {
                    failTask(id, start.key());
                    failRun(run, start.key() + ": " + f.reason(), owner, detail);
                }
                case TaskOutcome.ReconciliationRequired hold -> {
                    failTask(id, start.key());
                    moveRun(run, State.FAILED, hold.reason(), owner, "PROMOTION_RECONCILIATION_REQUIRED", hold.output());
                }
                case TaskOutcome.Blocked b -> {
                    int used = jdbc.queryForObject("select count(*) from task_attempt where run_id = ? and key = ? and handler = ?"
                            + " and plan_revision = ? and status <> 'ABANDONED'", Integer.class, id, start.key(), start.handler(),
                            run.planRevision());
                    if (used < t.maxAttempts()) {
                        jdbc.update("update task set status = 'PENDING' where run_id = ? and key = ?", id, start.key());
                        event(id, owner, "TASK_RETRY", run.state(), run.state(), with(with(detail, "reason", b.reason()), "attemptsUsed", used));
                    } else {
                        fallbackOrFail(run, t, "blocked " + used + " times: " + b.reason(), owner, detail);
                    }
                }
                case TaskOutcome.Unavailable u -> fallbackOrFail(run, t, u.reason(), owner, detail);
                case TaskOutcome.RolledBack rb -> {
                    // Retain the same terminal restoration evidence in the task snapshot and
                    // the immutable failed attempt. A failed smoke never becomes a success.
                    jdbc.update("update task set status = 'FAILED', output = ?::jsonb, output_sha256 = ?,"
                            + " input_sha256 = ?, plan_revision = ? where run_id = ? and key = ?",
                            out, sha(out), start.inputSha256(), run.planRevision(), id, start.key());
                    jdbc.update("insert into rollback (run_id, actor, cause, reason, from_commit, to_commit) values (?, 'workflow',"
                            + " 'SMOKE_FAILED', ?, ?, ?)", id, rb.reason(), rb.fromCommit(), rb.toCommit());
                    jdbc.update("update promotion set rolled_back_at = clock_timestamp() where run_id = ?", id);
                    moveRun(run, State.ROLLED_BACK, "smoke failed: " + rb.reason(), owner, "ROLLED_BACK",
                            with(with(detail, "from", rb.fromCommit()), "to", rb.toCommit()));
                }
            }
        });
    }

    private void afterSuccess(RunRecord run, String key, TaskOutcome.Success ok, String owner) {
        switch (key) {
            case "plan" -> expand(run, JSON.valueToTree(ok.output()), owner);
            case "release" -> {
                if (run.stopRequested()) {
                    // A stop accepted while release ran is honoured before review: the run stops here and
                    // enters review only after an explicit resume (Codex re-review of c1f5ff2, blocker 5).
                    event(run.id(), owner, "REVIEW_HELD_BY_STOP", run.state(), run.state(),
                            map("reason", run.stopReason(), "planRevision", run.planRevision()));
                    return;
                }
                enterReview(run, ok.output(), owner);
            }
            case "promote" -> {
                Map<String, Object> o = ok.output();
                // The trigger re-checks both approvals against the run before accepting this row.
                jdbc.update("insert into promotion (run_id, target_ref, previous_commit, candidate_commit, candidate_sha256,"
                        + " evidence_sha256) values (?, ?, ?, ?, ?, ?)", run.id(), o.get("targetRef"), o.get("previousCommit"),
                        o.get("candidateCommit"), o.get("candidateSha256"), o.get("evidenceSha256"));
                moveRun(run, State.PROMOTED, null, owner, "PROMOTED", map("candidateCommit", o.get("candidateCommit")));
            }
            default -> { }
        }
    }

    /** Applies the plan's task list: adds new tasks, updates changed ones, supersedes dropped ones. */
    void expand(RunRecord run, JsonNode planOutput, String owner) {
        Map<String, TaskRecord> existing = new LinkedHashMap<>();
        tasks(run.id()).forEach(t -> existing.put(t.key(), t));
        List<TaskGraph.Def> desired = TaskGraph.expansion(planOutput, run.spec());
        List<TaskGraph.Def> added = new ArrayList<>();
        List<String> keep = new ArrayList<>();
        for (TaskGraph.Def d : desired) {
            keep.add(d.key());
            TaskRecord t = existing.get(d.key());
            if (t == null) {
                added.add(d);
                continue;
            }
            JsonNode params = TaskGraph.mergeParams(t.params(), d.params());
            boolean same = params.equals(t.params()) && d.dependsOn().equals(t.dependsOn());
            if (!same || t.status() == TaskRecord.Status.SUPERSEDED) {
                jdbc.update("update task set params = ?::jsonb, depends_on = ?, status = case when status = 'SUPERSEDED' then 'PENDING'"
                        + " else status end where run_id = ? and key = ?", json(params), textArray(d.dependsOn()), run.id(), d.key());
            }
        }
        insertTasks(run.id(), added, run.planRevision());
        List<String> dropped = new ArrayList<>();
        for (TaskRecord t : existing.values()) {
            if (t.key().startsWith("impl-") && !keep.contains(t.key()) && t.status() != TaskRecord.Status.SUPERSEDED) {
                jdbc.update("update task set status = 'SUPERSEDED' where run_id = ? and key = ?", run.id(), t.key());
                dropped.add(t.key());
            }
        }
        event(run.id(), owner, "GRAPH_EXPANDED", run.state(), run.state(), map("planRevision", run.planRevision(),
                "added", added.stream().map(TaskGraph.Def::key).toList(), "superseded", dropped));
    }

    private void insertTasks(UUID id, List<TaskGraph.Def> defs, int revision) {
        Integer max = jdbc.queryForObject("select coalesce(max(seq), 0) from task where run_id = ?", Integer.class, id);
        int seq = max == null ? 0 : max;
        for (TaskGraph.Def d : defs) {
            jdbc.update("insert into task (run_id, key, stage, kind, fallback_kind, depends_on, params, max_attempts, seq, plan_revision)"
                    + " values (?, ?, ?, ?, ?, ?, ?::jsonb, ?, ?, ?)", id, d.key(), d.stage().name(), d.kind(), d.fallbackKind(),
                    textArray(d.dependsOn()), json(d.params()), maxAttempts, ++seq, revision);
        }
    }

    private void fallbackOrFail(RunRecord run, TaskRecord t, String reason, String owner, Map<String, Object> detail) {
        if (t.fallbackKind() != null && !t.usingFallback()) {
            jdbc.update("update task set status = 'PENDING', using_fallback = true where run_id = ? and key = ?", run.id(), t.key());
            event(run.id(), owner, "TASK_FALLBACK", run.state(), run.state(),
                    with(with(detail, "reason", reason), "fallback", t.fallbackKind()));
        } else {
            failTask(run.id(), t.key());
            failRun(run, t.key() + ": " + reason, owner, detail);
        }
    }

    /** Moves an EXECUTING run whose release succeeded into technical review (CAS on the run version). */
    private void enterReview(RunRecord run, Map<String, Object> releaseOutput, String owner) {
        Map<String, Object> o = releaseOutput;
        int n = jdbc.update("update workflow_run set state = 'AWAITING_TECHNICAL_REVIEW', patch_sha256 = ?, candidate_sha256 = ?,"
                + " evidence_sha256 = ?, base_commit = ?, candidate_commit = ? where id = ? and state = ? and version = ?",
                o.get("patchSha256"), o.get("candidateSha256"), o.get("evidenceSha256"), o.get("baseCommit"),
                o.get("candidateCommit"), run.id(), run.state().name(), run.version());
        cas(n, run.id());
        event(run.id(), owner, "RELEASE_READY", run.state(), State.AWAITING_TECHNICAL_REVIEW,
                map("planRevision", run.planRevision(), "evidenceSha256", o.get("evidenceSha256"),
                        "candidateCommit", o.get("candidateCommit")));
    }

    /**
     * After a resume: a run whose release already succeeded at this revision (a stop held it back
     * from review) enters review now. Returns false when there is no such release.
     */
    public boolean enterHeldReview(UUID id, String owner) {
        return Boolean.TRUE.equals(tx.execute(s -> {
            RunRecord run = lock(id);
            if (run.state() != State.EXECUTING || run.stopRequested()) {
                return false;
            }
            TaskRecord release = jdbc.query("select * from task where run_id = ? and key = 'release'", TASK, id).stream()
                    .findFirst().orElse(null);
            if (release == null || release.status() != TaskRecord.Status.SUCCEEDED) {
                return false;
            }
            enterReview(run, JSON.convertValue(release.output(), new com.fasterxml.jackson.core.type.TypeReference<Map<String, Object>>() { }), owner);
            return true;
        }));
    }

    private void failTask(UUID id, String key) {
        // Record the inputs it failed for, so the scheduler re-runs it only when those change
        // (without this a failed task on a PROMOTED run, smoke, was retried forever).
        jdbc.update("update task set status = 'FAILED', input_sha256 = (select a.input_sha256 from task_attempt a"
                + " where a.run_id = task.run_id and a.key = task.key order by a.attempt desc limit 1)"
                + " where run_id = ? and key = ?", id, key);
    }

    /** A promoted run is never failed: a smoke problem without a rollback is recorded, not hidden. */
    private void failRun(RunRecord run, String reason, String owner, Map<String, Object> detail) {
        if (run.state() == State.PROMOTED) {
            event(run.id(), owner, "SMOKE_INCONCLUSIVE", run.state(), run.state(), with(detail, "reason", reason));
            return;
        }
        moveRun(run, State.FAILED, reason, owner, "TASK_FAILED", detail);
    }

    // ---------------------------------------------------------------- reads

    public TaskRecord task(UUID id, String key) {
        return jdbc.query("select * from task where run_id = ? and key = ?", TASK, id, key).stream().findFirst()
                .orElseThrow(() -> new IllegalArgumentException("run " + id + " has no task " + key));
    }

    /**
     * The target's last-known-good release: the newest promotion into the same target (by the
     * release task's recorded target) whose smoke check passed and which was never rolled back,
     * other than this run. Null when the target never had one (a first release).
     */
    record GoodRelease(String commit, String scenario, String answer, String script) {}

    GoodRelease goodRelease(String target, UUID exceptRun) {
        return jdbc.query("select p.candidate_commit, w.scenario, w.clarification, w.scenario_spec ->> 'smoke'"
                + " from promotion p join workflow_run w on w.id = p.run_id"
                + " join task r on r.run_id = p.run_id and r.key = 'release' and r.output ->> 'target' = ?"
                + " join task s on s.run_id = p.run_id and s.key = 'smoke' and s.status = 'SUCCEEDED'"
                + " where p.rolled_back_at is null and p.run_id <> ?"
                + " and p.promoted_at <= coalesce((select promoted_at from promotion where run_id = ?), 'infinity')"
                + " order by p.promoted_at desc limit 1",
                (rs, i) -> new GoodRelease(rs.getString(1), rs.getString(2), rs.getString(3), rs.getString(4)),
                target, exceptRun, exceptRun).stream().findFirst().orElse(null);
    }

    public String lastKnownGood(String target, UUID exceptRun) {
        GoodRelease release = goodRelease(target, exceptRun);
        return release == null ? null : release.commit();
    }

    boolean priorPromotion(String target, UUID exceptRun) {
        return Boolean.TRUE.equals(jdbc.queryForObject("select exists(select 1 from promotion p join task r"
                + " on r.run_id = p.run_id and r.key = 'release' where r.output ->> 'target' = ? and p.run_id <> ?)",
                Boolean.class, target, exceptRun));
    }

    public JsonNode output(UUID id, String key) {
        return task(id, key).output();
    }

    public void event(UUID id, String actor, String kind, State from, State to, Map<String, ?> detail) {
        jdbc.update("insert into workflow_event (run_id, actor, kind, from_state, to_state, detail) values (?, ?, ?, ?, ?, ?::jsonb)",
                id, actor, kind, from == null ? null : from.name(), to == null ? null : to.name(), json(detail));
    }

    public List<Map<String, Object>> attempts(UUID id) {
        return jdbc.queryForList("select key, attempt, plan_revision, handler, status, recovered, input_sha256, output_sha256, reason,"
                + " started_at, finished_at, round((extract(epoch from (finished_at - started_at)) * 1000)::numeric) as millis"
                + " from task_attempt where run_id = ? order by started_at, key, attempt", id);
    }

    public List<Map<String, Object>> events(UUID id) {
        return jdbc.queryForList("select id, at, actor, kind, from_state, to_state, detail::text as detail"
                + " from workflow_event where run_id = ? order by id", id);
    }

    public List<Map<String, Object>> approvals(UUID id) {
        return jdbc.queryForList("select role, approver, decision, plan_revision, provenance, requirement_sha256, patch_sha256, candidate_sha256,"
                + " evidence_sha256, candidate_commit, decided_at from approval where run_id = ? order by id", id);
    }

    public Optional<Map<String, Object>> promotion(UUID id) {
        return jdbc.queryForList("select * from promotion where run_id = ?", id).stream().findFirst();
    }

    public List<Map<String, Object>> rollbacks(UUID id) {
        return jdbc.queryForList("select actor, cause, reason, from_commit, to_commit, at from rollback where run_id = ? order by id", id);
    }

    public Map<String, Object> metrics() {
        return jdbc.queryForMap("select * from workflow_metrics");
    }

    /**
     * Moves a ref only while holding the run's row lock as the lease owner, and records the operation receipt
     * (the event) in the same transaction. A takeover claim updates that row, so it waits until this commits:
     * there is no interval between the fence and the ref move in which another runner can act (Codex recheck
     * of PR 20, finding 5). If the commit fails after Git moved the ref, the attempt stays open and recovery
     * reconciles against the actual ref.
     */
    public void fencedRefMove(UUID id, String owner, Runnable move, String kind, State state, Map<String, ?> receipt) {
        tx.executeWithoutResult(s -> {
            if (jdbc.queryForList("select id from workflow_run where id = ? for update", UUID.class, id).isEmpty()) {
                throw new LeaseLostException(id);
            }
            fence(id, owner); // Check wall time after acquiring the lock, before the effect.
            TestHooks.pauseAt(home, "pause-after-fence");
            move.run();
            event(id, "workflow", kind, state, state, receipt);
        });
    }

    /** Whether this run recorded a fenced ref move of the given kind to the given commit (its operation receipt). */
    public boolean recordedRefMove(UUID id, String kind, String to) {
        return jdbc.queryForObject("select count(*) from workflow_event where run_id = ? and kind = ? and detail ->> 'to' = ?",
                Integer.class, id, kind, to) > 0;
    }

    /** The unique target row serializes competing claims before either runner reads main. */
    boolean reserveTarget(String target, UUID id, String owner) {
        return Boolean.TRUE.equals(jdbc.queryForObject("select reserve_workflow_target(?, ?, ?)",
                Boolean.class, target, id, owner));
    }

    public void fence(UUID id, String owner) {
        List<String> holder = jdbc.queryForList("select lease_owner from workflow_run where id = ? and lease_until > clock_timestamp()", String.class, id);
        if (holder.size() != 1 || !owner.equals(holder.get(0))) {
            throw new LeaseLostException(id);
        }
    }

    /** Attempts started since the run's budget clock last started (submission or resume). */
    public int attemptsInBudget(RunRecord run) {
        return jdbc.queryForObject("select count(*) from task_attempt where run_id = ? and started_at >= ? and status <> 'ABANDONED'",
                Integer.class, run.id(), run.budgetFrom());
    }

    // ---------------------------------------------------------------- helpers

    RunRecord lockOwned(UUID id, String owner) {
        RunRecord run = lock(id);
        fence(id, owner);
        return run;
    }

    RunRecord lock(UUID id) {
        boundDatabaseWork();
        return jdbc.query("select * from workflow_run where id = ? for update", RUN, id).stream().findFirst()
                .orElseThrow(() -> new IllegalArgumentException("no run " + id));
    }

    void moveRun(RunRecord run, State to, String reason, String actor, String kind, Map<String, Object> detail) {
        cas(jdbc.update("update workflow_run set state = ?, failure_reason = coalesce(?, failure_reason) where id = ? and state = ?"
                + " and version = ?", to.name(), reason, run.id(), run.state().name(), run.version()), run.id());
        event(run.id(), actor, kind, run.state(), to, reason == null ? detail : with(detail, "reason", reason));
    }

    static void cas(int updated, UUID id) {
        if (updated != 1) {
            throw new StaleStateException(id, null, null);
        }
    }

    private static String reason(TaskOutcome o) {
        return switch (o) {
            case TaskOutcome.Success x -> null;
            case TaskOutcome.Rejected x -> x.reason();
            case TaskOutcome.Blocked x -> x.reason();
            case TaskOutcome.Unavailable x -> x.reason();
            case TaskOutcome.Failed x -> x.reason();
            case TaskOutcome.ReconciliationRequired x -> x.reason();
            case TaskOutcome.Waiting x -> x.reason();
            case TaskOutcome.RolledBack x -> x.reason();
        };
    }

    private Array textArray(List<String> values) {
        return jdbc.execute((java.sql.Connection c) -> c.createArrayOf("text", values.toArray()));
    }

    static String json(Object value) {
        try {
            return JSON.writeValueAsString(value == null ? Map.of() : value);
        } catch (JsonProcessingException e) {
            throw new IllegalArgumentException(e);
        }
    }

    static JsonNode readTree(String json) {
        try {
            return json == null ? JSON.nullNode() : JSON.readTree(json);
        } catch (JsonProcessingException e) {
            throw new IllegalStateException(e);
        }
    }

    static String sha(String json) {
        return Digests.sha256(json.getBytes(StandardCharsets.UTF_8));
    }

    static Map<String, Object> with(Map<String, Object> m, String k, Object v) {
        Map<String, Object> copy = new LinkedHashMap<>(m);
        copy.put(k, v);
        return copy;
    }

    static Map<String, Object> map(Object... kv) {
        Map<String, Object> m = new LinkedHashMap<>();
        for (int i = 0; i < kv.length; i += 2) {
            m.put((String) kv[i], kv[i + 1]);
        }
        return m;
    }

    static final RowMapper<RunRecord> RUN = (ResultSet rs, int i) -> new RunRecord(
            rs.getObject("id", UUID.class), rs.getString("scenario"), rs.getString("requirement_text"),
            rs.getString("requirement_sha256"), rs.getString("fixture_path"), rs.getString("worker"),
            State.valueOf(rs.getString("state")), rs.getLong("version"), rs.getString("patch_sha256"),
            rs.getString("candidate_sha256"), rs.getString("evidence_sha256"), rs.getString("base_commit"),
            rs.getString("candidate_commit"), rs.getString("failure_reason"), rs.getObject("created_at", OffsetDateTime.class),
            rs.getBoolean("demo_mode"), rs.getInt("plan_revision"), rs.getBoolean("stop_requested"), rs.getString("stop_reason"),
            rs.getObject("budget_from", OffsetDateTime.class), rs.getString("scenario_dir"), rs.getString("scenario_spec"),
            rs.getString("clarification"));

    static final RowMapper<TaskRecord> TASK = (ResultSet rs, int i) -> new TaskRecord(
            rs.getObject("run_id", UUID.class), rs.getString("key"), TaskRecord.Stage.valueOf(rs.getString("stage")),
            rs.getString("kind"), rs.getString("fallback_kind"), rs.getBoolean("using_fallback"), strings(rs.getArray("depends_on")),
            readTree(rs.getString("params")), rs.getInt("max_attempts"), rs.getInt("seq"),
            TaskRecord.Status.valueOf(rs.getString("status")), rs.getString("input_sha256"), readTree(rs.getString("output")),
            rs.getString("output_sha256"), rs.getInt("plan_revision"));

    private static List<String> strings(Array a) throws SQLException {
        return a == null ? List.of() : List.copyOf(Arrays.asList((String[]) a.getArray()));
    }

    static void verifyPromotionBinding(RunRecord run, ApprovalGate.Binding expected) {
        if (expected != null) {
            String different = expected.difference(run);
            if (different != null) throw new PromotionRefusedException("stale: " + different, run.state());
        }
    }

    static final class PromotionRefusedException extends RuntimeException {
        final State state;

        PromotionRefusedException(String reason, State state) {
            super(reason);
            this.state = state;
        }
    }

    /** The run moved underneath us (another runner, or a person). The caller re-reads and continues. */
    public static final class StaleStateException extends RuntimeException {
        StaleStateException(UUID id, State expected, State actual) {
            super("run " + id + " is " + actual + ", expected " + expected);
        }
    }

    /** Our lease expired and another runner may own the run now. Stop without writing. */
    public static final class LeaseLostException extends RuntimeException {
        LeaseLostException(UUID id) {
            super("lease on run " + id + " lost");
        }
    }
}
