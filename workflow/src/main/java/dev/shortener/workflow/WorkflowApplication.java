package dev.shortener.workflow;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.context.ConfigurableApplicationContext;
import org.springframework.context.annotation.Bean;

/**
 * Command-line entry point. Every command is a separate process that reads and writes
 * only PostgreSQL and the workflow home, so any of them can be killed and re-run.
 *
 * <pre>
 *   submit   --scenario DIR | --requirement FILE --fixture FILE --worker NAME   create a run (RECEIVED)
 *   start    (same options as submit)                       submit, then drive to the first person gate
 *   scenario --dir DIR                                      same as start --scenario DIR
 *   run      --run ID                                       drive one run to its next person gate
 *   serve    [--poll-ms N] [--run ID]                       resume every runnable run (or one), forever
 *   status   --run ID                                       state, binding, tasks, approvals, promotion
 *   trace    --run ID                                       lineage: tasks, attempts, approvals, rollbacks, events
 *   metrics                                                 reliability metrics over all recorded runs
 *   approve  --run ID --role technical|owner --as NAME [--decision approve|reject] --plan-revision N
 *            --requirement-sha256 H --patch-sha256 H --candidate-sha256 H --evidence-sha256 H --commit C
 *   promote  --run ID [same binding flags as approve]       drive an approved run through promotion and smoke
 *   clarify  --run ID --answer A --as NAME                  answer the scenario's question (a changed answer re-plans)
 *   replan   --run ID --as NAME [--task KEY [--fixture F]] [--reason R]
 *   supersede --run ID --next-request-sha256 HEX [binding flags]    retire an isolated source candidate
 *   stop     --run ID --as NAME [--reason R]                safe stop
 *   resume   --run ID --reason R [--as NAME]                submitting OS account only, demo also requires --as owner
 *   rollback --run ID --as NAME --reason R                  restore main to the commit before this run's promotion
 * </pre>
 *
 * Exit codes: 0 the command did what it was asked and the run is healthy (waiting for a person, approved
 * or promoted); 1 the run ended REJECTED, FAILED or ROLLED_BACK, or promote did not end PROMOTED with a
 * passing smoke check; 2 usage error; 3 a person's action was refused; 4 the run is safely STOPPED; 5 the run
 * is still executing (another runner holds it).
 */
@SpringBootApplication
public class WorkflowApplication {
    static final Set<String> COMMANDS = Set.of("submit", "start", "scenario", "run", "serve", "status", "trace", "metrics",
            "approve", "promote", "clarify", "replan", "supersede", "stop", "resume", "rollback");

    @Bean
    WorkflowSettings workflowSettings(org.springframework.core.env.Environment env) {
        return WorkflowSettings.from(env::getProperty);
    }

    public static void main(String[] args) {
        Map<String, String> opts;
        String command;
        try {
            if (args.length == 0 || !COMMANDS.contains(args[0])) {
                throw new IllegalArgumentException("unknown command");
            }
            command = args[0];
            opts = options(args);
        } catch (IllegalArgumentException e) {
            System.err.println("usage: workflow <" + String.join("|", new java.util.TreeSet<>(COMMANDS)) + "> [--option value]...  ("
                    + e.getMessage() + ")");
            System.exit(2);
            return;
        }
        int code;
        try (ConfigurableApplicationContext ctx = SpringApplication.run(WorkflowApplication.class)) {
            code = new Commands(ctx).execute(command, opts);
        } catch (IllegalArgumentException e) {
            System.err.println("error: " + e.getMessage());
            code = 2;
        }
        System.exit(code);
    }

    static Map<String, String> options(String[] args) {
        Map<String, String> opts = new HashMap<>();
        for (int i = 1; i < args.length; i += 2) {
            if (!args[i].startsWith("--") || i + 1 >= args.length) {
                throw new IllegalArgumentException("expected --name value pairs");
            }
            opts.put(args[i].substring(2), args[i + 1]);
        }
        return opts;
    }

    /**
     * Exit code for a command that drove a run: 0 waiting for a person or finished well, 1 ended badly,
     * 4 safely stopped, 5 still executing (another runner holds it, or it was interrupted).
     */
    static int driven(State s) {
        if (s == null) {
            return 1;
        }
        return switch (s) {
            case REJECTED, FAILED, ROLLED_BACK -> 1;
            case STOPPED -> 4;
            case RECEIVED, EXECUTING -> 5;
            case AWAITING_CLARIFICATION, AWAITING_TECHNICAL_REVIEW, AWAITING_OWNER_APPROVAL, APPROVED, PROMOTED -> 0;
            default -> 1;
        };
    }

    static final class Commands {
        private final RunStore store;
        private final WorkflowEngine engine;
        private final ApprovalGate gate;
        private final RunControl control;

        Commands(ConfigurableApplicationContext ctx) {
            store = ctx.getBean(RunStore.class);
            engine = ctx.getBean(WorkflowEngine.class);
            gate = ctx.getBean(ApprovalGate.class);
            control = ctx.getBean(RunControl.class);
        }

        int execute(String command, Map<String, String> o) {
            try {
                return switch (command) {
                    case "submit" -> print(status(submit(o)), 0);
                    case "start", "scenario" -> {
                        if (command.equals("scenario")) {
                            o.put("scenario", need(o, "dir"));
                        }
                        UUID id = submit(o);
                        int code = driven(engine.drive(id));
                        yield print(status(id), code);
                    }
                    case "run" -> {
                        UUID id = run(o);
                        int code = driven(engine.drive(id));
                        yield print(status(id), code);
                    }
                    case "promote" -> promote(o);
                    case "serve" -> serve(Long.parseLong(o.getOrDefault("poll-ms", "500")), o.containsKey("run") ? run(o) : null);
                    case "status" -> print(status(run(o)), 0);
                    case "trace" -> print(trace(run(o)), 0);
                    case "metrics" -> print(store.metrics(), 0);
                    case "approve" -> approve(o);
                    case "clarify" -> control(o, control.clarify(run(o), need(o, "as"), need(o, "answer")));
                    case "replan" -> control(o, control.replan(run(o), need(o, "as"), o.get("task"),
                            o.containsKey("fixture") ? Path.of(o.get("fixture")) : null, o.getOrDefault("reason", "operator re-plan")));
                    case "supersede" -> result(run(o), control.supersede(run(o), binding(o), need(o, "next-request-sha256")));
                    case "stop" -> control(o, control.stop(run(o), need(o, "as"), o.getOrDefault("reason", "operator stop")));
                    case "resume" -> control(o, control.resume(run(o), o.get("as"), o.get("reason")));
                    case "rollback" -> result(run(o), control.rollback(run(o), need(o, "as"), need(o, "reason")));
                    default -> 2;
                };
            } catch (IllegalArgumentException e) {
                throw e;
            } catch (Exception e) {
                throw new IllegalArgumentException(e.getClass().getSimpleName() + ": " + e.getMessage());
            }
        }

        /** A person's action; when accepted, the run is driven to its next gate. */
        private int control(Map<String, String> o, RunControl.Result r) {
            if (!r.accepted()) {
                return result(run(o), r);
            }
            UUID id = run(o);
            State s = r.state() == State.EXECUTING ? engine.drive(id) : r.state();
            Map<String, Object> out = status(id);
            out.put("action", RunStore.map("accepted", true, "reason", r.reason()));
            return print(out, driven(s));
        }

        private int result(UUID id, RunControl.Result r) {
            Map<String, Object> out = new LinkedHashMap<>();
            out.put("run", id.toString());
            out.put("accepted", r.accepted());
            out.put("reason", r.reason());
            out.put("state", r.state() == null ? null : r.state().name());
            return print(out, r.accepted() ? 0 : 3);
        }

        private UUID submit(Map<String, String> o) throws java.io.IOException {
            if (o.containsKey("scenario")) {
                Scenario s = Scenario.load(Path.of(o.get("scenario")));
                if (o.containsKey("request") && o.containsKey("request-file")) throw new IllegalArgumentException("supply only one request input");
                if (o.containsKey("request")) s = s.withRequest(need(o, "request"));
                if (o.containsKey("request-file")) {
                    Path request = Path.of(need(o, "request-file"));
                    if (!Files.isRegularFile(request, java.nio.file.LinkOption.NOFOLLOW_LINKS) || Files.size(request) > 1024)
                        throw new IllegalArgumentException("invalid bounded request file");
                    s = s.withRequest(Files.readString(request, StandardCharsets.UTF_8));
                }
                return store.create(s, s.requirementText(), "operator");
            }
            if (o.containsKey("request") || o.containsKey("request-file")) throw new IllegalArgumentException("request input requires --scenario");
            Path requirement = Path.of(need(o, "requirement"));
            Path fixture = Path.of(need(o, "fixture")).toAbsolutePath().normalize();
            String worker = Identity.require(need(o, "worker"), "--worker");
            String text = Files.readString(requirement, StandardCharsets.UTF_8);
            if (!Files.isRegularFile(fixture)) {
                throw new IllegalArgumentException("fixture not found: " + fixture);
            }
            Scenario s = Scenario.legacy(text, fixture, worker);
            if (s.targetPaths().isEmpty()) {
                throw new IllegalArgumentException("requirement does not name exactly one file to add; use a scenario");
            }
            return store.create(s, text, "operator");
        }

        private int serve(long pollMs, UUID only) {
            System.out.println("{\"serving\":true,\"runner\":\"" + engine.owner() + "\"}");
            System.out.flush();
            while (true) {
                if (only == null) {
                    engine.resumeAll();
                } else if (!store.find(only).orElseThrow().state().waitingForPerson()) {
                    engine.drive(only);
                }
                try {
                    Thread.sleep(pollMs);
                } catch (InterruptedException e) {
                    return 0;
                }
            }
        }

        private int approve(Map<String, String> o) {
            UUID id = run(o);
            ApprovalGate.Role role = ApprovalGate.Role.valueOf(need(o, "role").toUpperCase());
            ApprovalGate.Decision decision = ApprovalGate.Decision.valueOf(o.getOrDefault("decision", "approve").toUpperCase());
            ApprovalGate.Result r = gate.decide(id, role, need(o, "as"), decision, binding(o), o.get("signature"));
            Map<String, Object> out = new LinkedHashMap<>();
            out.put("run", id.toString());
            out.put("accepted", r.accepted());
            out.put("reason", r.reason());
            out.put("state", r.state() == null ? null : r.state().name());
            return print(out, r.accepted() ? 0 : 3);
        }

        private static ApprovalGate.Binding binding(Map<String, String> o) {
            return new ApprovalGate.Binding(need(o, "requirement-sha256"), need(o, "patch-sha256"),
                    need(o, "candidate-sha256"), need(o, "evidence-sha256"), need(o, "commit"),
                    Integer.parseInt(need(o, "plan-revision")));
        }

        private int promote(Map<String, String> o) {
            UUID id = run(o);
            // Legacy operators can still explicitly drive an already approved run.
            ApprovalGate.Binding seen = o.keySet().equals(Set.of("run")) ? null : binding(o);
            try {
                State s = engine.drive(id, seen);
                return store.readSnapshot(() -> {
                    boolean smoked = s == State.PROMOTED
                            && store.task(id, "smoke").status() == TaskRecord.Status.SUCCEEDED;
                    return print(projection(id, false), smoked ? 0 : 1);
                });
            } catch (RunStore.PromotionRefusedException e) {
                return result(id, new RunControl.Result(false, e.getMessage(), e.state));
            }
        }

        private Map<String, Object> status(UUID id) {
            return store.readSnapshot(() -> projection(id, false));
        }

        private Map<String, Object> trace(UUID id) {
            return store.readSnapshot(() -> projection(id, true));
        }

        private Map<String, Object> projection(UUID id, boolean trace) {
            RunRecord r = store.find(id).orElseThrow(() -> new IllegalArgumentException("no run " + id));
            Map<String, Object> out = new LinkedHashMap<>();
            out.put("run", r.id().toString());
            out.put("scenario", r.scenario());
            out.put("state", r.state().name());
            out.put("planRevision", r.planRevision());
            out.put("worker", r.worker());
            out.put("demoMode", r.demoMode());
            // A run approved before the graph migration carries typed approvals even where demo_mode
            // is false (it predates V2); its approvals say so (Codex re-review of c1f5ff2, blocker 6).
            List<Map<String, Object>> approvals = store.approvals(id);
            boolean legacyTyped = approvals.stream().anyMatch(a -> "typed-demo-v1".equals(a.get("provenance")));
            out.put("approvalMode", r.demoMode() ? (SourceReview.required(r.spec()) ? "demo (signed)" : "demo (typed)") : legacyTyped ? "legacy typed (before the task graph)" : "normal");
            out.put("clarification", r.clarification());
            out.put("stopRequested", r.stopRequested());
            out.put("failureReason", r.failureReason());
            Map<String, Object> binding = new LinkedHashMap<>();
            binding.put("planRevision", r.planRevision());
            binding.put("requirementSha256", r.requirementSha256());
            binding.put("patchSha256", r.patchSha256());
            binding.put("candidateSha256", r.candidateSha256());
            binding.put("evidenceSha256", r.evidenceSha256());
            binding.put("baseCommit", r.baseCommit());
            binding.put("candidateCommit", r.candidateCommit());
            out.put("binding", binding);
            List<Map<String, Object>> tasks = new java.util.ArrayList<>();
            for (TaskRecord t : store.tasks(id)) {
                Map<String, Object> task = RunStore.map("key", t.key(), "stage", t.stage().name(), "status", t.status().name(),
                        "handler", t.handler(), "dependsOn", t.dependsOn(), "outputSha256", t.outputSha256());
                if (trace) {
                    task.putAll(RunStore.map("kind", t.kind(), "fallbackKind", t.fallbackKind(), "usingFallback", t.usingFallback(),
                            "params", t.params(), "planRevision", t.planRevision(), "inputSha256", t.inputSha256(), "output", t.output()));
                }
                tasks.add(task);
            }
            out.put("tasks", tasks);
            out.put("approvals", approvals);
            out.put("promotion", store.promotion(id).orElse(null));
            out.put("rollbacks", store.rollbacks(id));
            if (trace) {
                out.put("attempts", store.attempts(id));
                out.put("events", store.events(id));
            }
            return out;
        }

        private static UUID run(Map<String, String> o) {
            return UUID.fromString(need(o, "run"));
        }

        private static String need(Map<String, String> o, String key) {
            String v = o.get(key);
            if (v == null || v.isBlank()) {
                throw new IllegalArgumentException("missing --" + key);
            }
            return v;
        }

        private static int print(Object value, int code) {
            try {
                System.out.println(RunStore.JSON.writeValueAsString(value));
            } catch (Exception e) {
                System.out.println(String.valueOf(value));
            }
            System.out.flush();
            return code;
        }
    }
}
