package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.nio.file.Path;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.CompletionService;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorCompletionService;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.springframework.dao.DataAccessException;
import org.springframework.stereotype.Service;

/**
 * The scheduler. A runner takes a lease on a run, then repeatedly reconciles the task
 * graph (re-running what an upstream change made stale), starts every ready task on a
 * bounded worker pool, and records each result with the next state in one transaction.
 * It stops at a human gate (clarification, review, approval), a safe stop, or a terminal
 * state. All state lives in PostgreSQL, so a killed runner is replaced by starting
 * another: committed tasks are kept and the ones in flight are reconciled.
 */
@Service
public class WorkflowEngine {
    private final RunStore store;
    private final WorkflowSettings settings;
    private final Map<String, TaskHandler> handlers = new HashMap<>();
    private final String runnerId = "runner-" + UUID.randomUUID();
    private final ExecutorService pool;
    private static final ScheduledExecutorService HEARTBEAT = Executors.newSingleThreadScheduledExecutor(daemon("lease-heartbeat"));

    public WorkflowEngine(RunStore store, WorkflowSettings settings, List<TaskHandler> taskHandlers) {
        this.store = store;
        this.settings = settings;
        taskHandlers.forEach(h -> handlers.put(h.kind(), h));
        for (String k : List.of("requirements", "baseline", "clarify", "design", "plan", "replay-proposal", "live-proposal", "integrate", "verify",
                "security-scan", "change-note", "release", "promote", "smoke")) {
            if (!handlers.containsKey(k)) {
                throw new IllegalStateException("missing task handler " + k);
            }
        }
        this.pool = Executors.newFixedThreadPool(settings.parallelism(), daemon("task-worker"));
    }

    public String owner() {
        return runnerId;
    }

    /** Tasks whose side effect is a ref move; their results are reconciled, never overwritten with a failure. */
    static final java.util.Set<String> MOVES_REFS = java.util.Set.of("promote", "smoke");

    private record Done(RunStore.Start start, TaskOutcome outcome) {}

    /** Drives one run until it waits for a person, finishes, or another runner holds it. */
    public State drive(UUID id) {
        return drive(id, null);
    }

    State drive(UUID id, ApprovalGate.Binding expectedPromotion) {
        // A fresh lease token per drive: two drives in one process never share a claim, and a runner whose
        // lease expired cannot act under the token of the runner that took over (fencing).
        String owner = runnerId + "/" + UUID.randomUUID();
        if (!store.claim(id, owner, settings.lease())) {
            State state = currentState(id);
            if (expectedPromotion != null) {
                throw new RunStore.PromotionRefusedException("another runner holds the run", state);
            }
            return state;
        }
        ScheduledFuture<?> heartbeat = HEARTBEAT.scheduleAtFixedRate(() -> renew(id, owner), heartbeatMillis(), heartbeatMillis(),
                TimeUnit.MILLISECONDS);
        CompletionService<Done> done = new ExecutorCompletionService<>(pool);
        Map<String, Future<Done>> inflight = new HashMap<>();
        Map<String, Long> notBefore = new HashMap<>();
        try {
            if (expectedPromotion != null) {
                RunRecord run = store.find(id).orElseThrow();
                if (run.state() != State.APPROVED) {
                    throw new RunStore.PromotionRefusedException("promotion requires an approved run", run.state());
                }
                RunStore.verifyPromotionBinding(run, expectedPromotion);
            } else if (currentState(id) == State.RECEIVED) {
                store.move(id, owner, State.RECEIVED, State.EXECUTING, null, "EXECUTION_STARTED");
            }
            while (true) {
                RunStore.Plan plan = store.reconcile(id, owner, k -> handlers.get(k).pure(), expectedPromotion);
                RunRecord run = plan.run();
                if (run.state() == State.EXECUTING && !run.stopRequested()) {
                    String over = budgetExceeded(run);
                    if (over != null) {
                        store.requestStop(id, "workflow", "budget: " + over);
                        continue;
                    }
                }
                long now = System.currentTimeMillis();
                // Tasks a dead runner left RUNNING are resumed first, as recovering attempts.
                for (TaskRecord t : plan.tasks()) {
                    if (t.status() == TaskRecord.Status.RUNNING && !inflight.containsKey(t.key())) {
                        start(id, t.key(), owner, done, inflight, expectedPromotion);
                    }
                }
                for (String key : plan.ready()) {
                    if (!inflight.containsKey(key) && notBefore.getOrDefault(key, 0L) <= now) {
                        start(id, key, owner, done, inflight, expectedPromotion);
                    }
                }
                if (inflight.isEmpty()) {
                    long wait = plan.ready().stream().mapToLong(k -> notBefore.getOrDefault(k, 0L) - now).filter(w -> w > 0).min().orElse(0);
                    if (wait > 0) {
                        Thread.sleep(wait);
                        continue;
                    }
                    return settle(id, owner);
                }
                Future<Done> f = done.poll(250, TimeUnit.MILLISECONDS);
                if (f == null) {
                    continue;
                }
                Done d = result(f);
                inflight.remove(d.start().key());
                if (d.outcome() instanceof TaskOutcome.Blocked) {
                    notBefore.put(d.start().key(), System.currentTimeMillis() + Math.min(5_000L, 250L * d.start().attempt()));
                }
            }
        } catch (RunStore.StaleStateException | RunStore.LeaseLostException e) {
            return currentState(id);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return currentState(id);
        } catch (RunStore.PromotionRefusedException e) {
            throw e;
        } catch (RuntimeException e) {
            // Never let one run take the runner down; the run stays where it is and is retried later.
            System.err.println("run " + id + ": " + e.getClass().getSimpleName() + ": " + e.getMessage());
            return currentState(id);
        } finally {
            // Never hand the run to another runner while one of our tasks may still be acting.
            for (Future<Done> f : inflight.values()) {
                try {
                    f.get();
                } catch (Exception ignored) {
                    // its own transaction already failed; the attempt stays STARTED and is recovered later
                }
            }
            heartbeat.cancel(false);
            store.release(id, owner);
        }
    }

    private void start(UUID id, String key, String owner, CompletionService<Done> done, Map<String, Future<Done>> inflight,
                       ApprovalGate.Binding expectedPromotion) {
        RunStore.Start st = store.begin(id, key, owner, settings.runMaxAttempts(), expectedPromotion);
        if (st != null) {
            inflight.put(key, done.submit(() -> execute(id, st, owner)));
        }
    }

    private Done execute(UUID id, RunStore.Start st, String owner) {
        RunRecord run = store.find(id).orElseThrow();
        Map<String, TaskRecord> byKey = new HashMap<>();
        store.tasks(id).forEach(t -> byKey.put(t.key(), t));
        TaskRecord task = byKey.get(st.key());
        Map<String, JsonNode> deps = new HashMap<>();
        Map<String, String> depSha = new HashMap<>();
        for (String d : task.dependsOn()) {
            if (!task.orderOnly().contains(d)) {
                deps.put(d, byKey.get(d).output());
                depSha.put(d, byKey.get(d).outputSha256());
            }
        }
        // Each claim of an attempt works in its own directory, so a paused former owner that resumes
        // cannot touch its replacement's files (Codex re-review of c1f5ff2, blocker 4).
        Path workDir = settings.runDir(id).resolve("tasks").resolve(st.key() + "-r" + st.planRevision() + "-a" + st.attempt())
                .resolve("claim-" + Digests.sha256(owner.getBytes(java.nio.charset.StandardCharsets.UTF_8)).substring(0, 12));
        TaskOutcome outcome;
        try {
            outcome = handlers.get(st.handler()).run(new TaskContext(run, run.spec(), task, st.attempt(), st.recovering(), workDir,
                    deps, depSha, owner));
        } catch (RunStore.LeaseLostException e) {
            // Fenced out (another runner holds the run now): stop here and record nothing.
            throw e;
        } catch (Exception e) {
            if (MOVES_REFS.contains(st.key())) {
                // The ref may have moved before the exception. Leave the attempt open; the next runner reconciles it.
                throw new RunStore.LeaseLostException(id);
            }
            outcome = new TaskOutcome.Blocked(e.getClass().getSimpleName() + ": " + e.getMessage());
        }
        CrashPoint.at("after-effect:" + st.key());
        try {
            CrashPoint.failRecord(st.key());
            store.finish(id, st, owner, outcome);
        } catch (DataAccessException | IllegalArgumentException e) {
            if (MOVES_REFS.contains(st.key())) {
                // The ref may already have moved. Never record a failure over it: leave the attempt open so the
                // next runner recovers it and reconciles against the ref (Codex review of PR 13).
                throw new RunStore.LeaseLostException(id);
            }
            // The result itself could not be stored (for example a trigger refused it): fail the task with a fixed reason.
            outcome = new TaskOutcome.Failed("result could not be recorded: " + e.getClass().getSimpleName() + ": " + firstLine(e));
            store.finish(id, st, owner, outcome);
        }
        return new Done(st, outcome);
    }

    /** Nothing is running and nothing can start: decide what the run is waiting for. */
    private State settle(UUID id, String owner) {
        RunRecord run = store.find(id).orElseThrow();
        if (run.state() != State.EXECUTING) {
            return run.state();
        }
        if (run.stopRequested()) {
            store.move(id, owner, State.EXECUTING, State.STOPPED, "safe stop: " + run.stopReason(), "STOPPED");
            return State.STOPPED;
        }
        if (store.enterHeldReview(id, owner)) {
            return State.AWAITING_TECHNICAL_REVIEW;
        }
        List<TaskRecord> tasks = store.tasks(id);
        if (tasks.stream().anyMatch(t -> t.status() == TaskRecord.Status.WAITING)) {
            store.move(id, owner, State.EXECUTING, State.AWAITING_CLARIFICATION, null, "AWAITING_CLARIFICATION");
            return State.AWAITING_CLARIFICATION;
        }
        var failed = tasks.stream().filter(t -> t.status() == TaskRecord.Status.FAILED).map(TaskRecord::key).toList();
        if (!failed.isEmpty()) {
            store.move(id, owner, State.EXECUTING, State.REJECTED, "tasks " + failed + " still fail for the same inputs", "TASK_REJECTED");
            return State.REJECTED;
        }
        store.move(id, owner, State.EXECUTING, State.FAILED, "no task can run (graph stalled)", "GRAPH_STALLED");
        return State.FAILED;
    }

    private String budgetExceeded(RunRecord run) {
        int used = store.attemptsInBudget(run);
        if (used >= settings.runMaxAttempts()) {
            return used + " task attempts used, limit " + settings.runMaxAttempts();
        }
        Duration age = Duration.between(run.budgetFrom(), OffsetDateTime.now());
        if (age.compareTo(settings.runDeadline()) > 0) {
            return "wall-clock limit " + settings.runDeadline().toSeconds() + "s exceeded";
        }
        return null;
    }

    private static Done result(Future<Done> f) throws InterruptedException {
        try {
            return f.get();
        } catch (ExecutionException e) {
            if (e.getCause() instanceof RuntimeException r) {
                throw r;
            }
            throw new IllegalStateException(e.getCause());
        }
    }

    void renew(UUID id, String owner) {
        try {
            store.renew(id, owner, settings.lease());
        } catch (RuntimeException ignored) {
            // a failed renewal surfaces as LeaseLostException when the next result is committed
        }
    }

    private long heartbeatMillis() {
        return Math.max(200L, settings.lease().toMillis() / 3);
    }

    private State currentState(UUID id) {
        return store.find(id).map(RunRecord::state).orElse(null);
    }

    /** One pass over every run a runner should pick up. */
    public int resumeAll() {
        int n = 0;
        for (UUID id : store.resumable()) {
            try {
                drive(id);
            } catch (RuntimeException e) {
                System.err.println("run " + id + ": " + e.getMessage());
            }
            n++;
        }
        return n;
    }

    private static String firstLine(Throwable e) {
        Throwable t = e;
        while (t.getCause() != null) {
            t = t.getCause();
        }
        String m = String.valueOf(t.getMessage());
        int nl = m.indexOf('\n');
        return nl > 0 ? m.substring(0, nl) : m;
    }

    private static java.util.concurrent.ThreadFactory daemon(String name) {
        AtomicInteger n = new AtomicInteger();
        return r -> {
            Thread t = new Thread(r, name + "-" + n.incrementAndGet());
            t.setDaemon(true);
            return t;
        };
    }
}
