package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;

/**
 * The shape of a run's dependency graph and the rules that make it resumable and
 * re-plannable. Pure functions only; {@link RunStore} applies them in transactions.
 *
 * <pre>
 * requirements -> baseline (binds the target's base commit)
 * requirements -> [clarify] -> design -> plan -> impl-* (parallel, per plan) -> integrate (join)
 *   -> test -> { security, docs } (parallel) -> release (join, release readiness)
 *   -> [technical review] -> [owner approval] -> promote -> smoke (rollback on failure)
 * </pre>
 *
 * A task's input digest is the hash of its parameters and its dependencies' output
 * digests. A succeeded task stays current only while that digest is unchanged, so a
 * changed upstream output re-runs exactly the tasks downstream of it. Pure tasks whose
 * input digest matches an earlier success reuse that result instead of running again.
 */
public final class TaskGraph {
    private TaskGraph() {}

    /** A task definition, before it is stored. */
    public record Def(String key, TaskRecord.Stage stage, String kind, String fallbackKind, List<String> dependsOn,
                      Map<String, Object> params) {}

    /** The tasks every run starts with; the plan task adds the rest. */
    static List<Def> seed(Scenario s) {
        List<Def> out = new ArrayList<>();
        out.add(new Def("requirements", TaskRecord.Stage.REQUIREMENTS, "requirements", null, List.of(), Map.of()));
        // Binds the target's base commit before anything is verified (Codex review, finding 2).
        out.add(new Def("baseline", TaskRecord.Stage.DESIGN, "baseline", null, List.of("requirements"), Map.of()));
        List<String> designDeps = new ArrayList<>(List.of("requirements"));
        if (s.hasClarification()) {
            out.add(new Def("clarify", TaskRecord.Stage.REQUIREMENTS, "clarify", null, List.of("requirements"), Map.of()));
            designDeps.add("clarify");
        }
        out.add(new Def("design", TaskRecord.Stage.DESIGN, "design", null, designDeps, Map.of()));
        out.add(new Def("plan", TaskRecord.Stage.DESIGN, "plan", null, List.of("design"), Map.of()));
        if (hasImpactPrediction(s)) {
            // Brownfield: the pre-edit prediction is recorded in the run before any implementation task.
            out.add(new Def("impact-prediction", TaskRecord.Stage.DESIGN, "impact-prediction", null, List.of("design"), Map.of()));
        }
        return out;
    }

    static boolean hasImpactPrediction(Scenario s) {
        try {
            return ImpactPredictionTask.pin(s) != null;
        } catch (java.io.IOException e) {
            throw new java.io.UncheckedIOException(e);
        }
    }

    /** Plan task ids as written in plan.json (T1, b2, main ...). */
    static final String PLAN_ID = "^[A-Za-z][A-Za-z0-9-]{0,40}$";

    /** Task key of a plan entry: keys are lower case, so ids differing only in case are refused at planning. */
    static String implKey(String planId) {
        return "impl-" + planId.toLowerCase(java.util.Locale.ROOT);
    }

    /** Tasks the plan output asks for: one implementation task per plan entry, then the fixed tail. */
    static List<Def> expansion(JsonNode plan, Scenario s) {
        List<Def> out = new ArrayList<>();
        List<String> impl = new ArrayList<>();
        boolean prediction = hasImpactPrediction(s);
        for (JsonNode t : plan.path("tasks")) {
            String key = implKey(t.path("id").asText());
            impl.add(key);
            List<String> deps = new ArrayList<>(List.of("plan"));
            List<String> orderOnly = new ArrayList<>(List.of("plan"));
            if (prediction) {
                deps.add("impact-prediction");
                orderOnly.add("impact-prediction");
            }
            t.path("dependsOn").forEach(d -> deps.add(implKey(d.asText())));
            Map<String, Object> params = new LinkedHashMap<>();
            params.put("taskId", t.path("id").asText());
            params.put("fixture", t.path("fixture").asText());
            params.put("fixtureSha256", t.path("fixtureSha256").asText());
            params.put("targetPaths", RunStore.JSON.convertValue(t.path("targetPaths"), List.class));
            params.put("orderOnly", orderOnly);
            params.put("stage", t.path("stage").asText("implementation"));
            TaskRecord.Stage stage = switch (t.path("stage").asText("")) {
                case "testing" -> TaskRecord.Stage.TESTING;
                case "documentation" -> TaskRecord.Stage.DOCUMENTATION;
                default -> TaskRecord.Stage.IMPLEMENTATION;
            };
            out.add(new Def(key, stage, (s.generated() || s.live()) ? "live-proposal" : "replay-proposal",
                    !s.generated() && s.live() ? "replay-proposal" : null, deps, params));
        }
        out.add(new Def("integrate", TaskRecord.Stage.IMPLEMENTATION, "integrate", null, impl, Map.of()));
        out.add(new Def("test", TaskRecord.Stage.TESTING, "verify", null, List.of("design", "baseline", "integrate"), Map.of()));
        out.add(new Def("security", TaskRecord.Stage.TESTING, "security-scan", null, List.of("test"), Map.of()));
        out.add(new Def("docs", TaskRecord.Stage.DOCUMENTATION, "change-note", null,
                List.of("requirements", "design", "plan", "integrate", "test"), Map.of()));
        List<String> releaseDeps = new ArrayList<>(List.of("design", "baseline", "test", "security", "docs"));
        if (prediction) {
            out.add(new Def("impact-check", TaskRecord.Stage.TESTING, "impact-check", null, List.of("impact-prediction", "test"), Map.of()));
            releaseDeps.add("impact-check");
        }
        out.add(new Def("release", TaskRecord.Stage.RELEASE_READINESS, "release", null, releaseDeps, Map.of()));
        out.add(new Def("promote", TaskRecord.Stage.RELEASE, "promote", null, List.of("release"), Map.of()));
        out.add(new Def("smoke", TaskRecord.Stage.RELEASE, "smoke", null, List.of("promote", "release"), Map.of()));
        return out;
    }

    /** Tasks whose result depends on which plan revision they belong to (they bind or move refs). */
    static final Set<String> REVISION_BOUND = Set.of("baseline", "release", "promote", "smoke");

    /**
     * The task's input digest given the current graph, or null while any dependency has
     * not succeeded. Order-only dependencies gate readiness but are not hashed.
     */
    static String inputSha(TaskRecord t, Map<String, TaskRecord> byKey, RunRecord run) {
        Map<String, Object> deps = new TreeMap<>();
        for (String d : t.dependsOn()) {
            TaskRecord dep = byKey.get(d);
            if (dep == null || dep.status() != TaskRecord.Status.SUCCEEDED) {
                return null;
            }
            if (!t.orderOnly().contains(d)) {
                deps.put(d, dep.outputSha256());
            }
        }
        Map<String, Object> in = new TreeMap<>();
        in.put("key", t.key());
        in.put("params", t.params());
        in.put("deps", deps);
        switch (t.key()) {
            case "requirements" -> {
                in.put("requirementSha256", run.requirementSha256());
                String request = run.spec().submittedRequest();
                if (request != null) in.put("submittedRequestSha256", RequirementIntake.sha(request));
            }
            case "clarify" -> in.put("clarification", run.clarification());
            default -> { }
        }
        if (REVISION_BOUND.contains(t.key())) {
            in.put("planRevision", run.planRevision());
        }
        return Digests.sha256(RunStore.json(in).getBytes(StandardCharsets.UTF_8));
    }

    /** Topological order (Kahn), ties broken by seq. Superseded tasks are left out. */
    static List<TaskRecord> order(List<TaskRecord> tasks) {
        return TaskOrder.order(tasks.stream()
                .filter(t -> t.status() != TaskRecord.Status.SUPERSEDED).toList());
    }

    /** Checks plan entries: ids, references, acyclicity, disjoint target paths inside the scenario's. */
    static String planRefusal(List<Map<String, Object>> entries, List<String> allowed) {
        Map<String, List<String>> deps = new LinkedHashMap<>();
        List<String> claimed = new ArrayList<>();
        Set<String> keys = new TreeSet<>();
        for (Map<String, Object> e : entries) {
            String id = String.valueOf(e.get("id"));
            if (!id.matches(PLAN_ID) || deps.containsKey(id) || !keys.add(implKey(id))) {
                return "plan task id invalid or repeated: " + id;
            }
            @SuppressWarnings("unchecked")
            List<String> paths = (List<String>) e.get("targetPaths");
            if (paths == null || paths.isEmpty()) {
                return "plan task " + id + " names no target paths";
            }
            for (String p : paths) {
                String why = Policy.patternRefusal(p, allowed);
                if (why != null) {
                    return "plan task " + id + ": " + why;
                }
                for (String c : claimed) {
                    if (Policy.overlaps(c, p)) {
                        return "plan tasks overlap on " + p + " and " + c + "; tasks must own disjoint files";
                    }
                }
                claimed.add(p);
            }
            @SuppressWarnings("unchecked")
            List<String> d = (List<String>) e.getOrDefault("dependsOn", List.of());
            deps.put(id, d);
        }
        if (deps.isEmpty()) {
            return "plan has no tasks";
        }
        Map<String, Integer> state = new HashMap<>();
        for (String id : deps.keySet()) {
            for (String d : deps.get(id)) {
                if (!deps.containsKey(d)) {
                    return "plan task " + id + " depends on unknown task " + d;
                }
            }
        }
        for (String id : deps.keySet()) {
            if (cyclic(id, deps, state)) {
                return "plan tasks depend on each other in a cycle";
            }
        }
        return null;
    }

    private static boolean cyclic(String id, Map<String, List<String>> deps, Map<String, Integer> state) {
        int s = state.getOrDefault(id, 0);
        if (s == 1) {
            return true;
        }
        if (s == 2) {
            return false;
        }
        state.put(id, 1);
        for (String d : deps.get(id)) {
            if (cyclic(d, deps, state)) {
                return true;
            }
        }
        state.put(id, 2);
        return false;
    }

    /** Params with an operator override (from {@code replan --task}) applied. */
    static JsonNode effectiveParams(JsonNode params) {
        if (!params.path("override").isObject()) {
            return params;
        }
        ObjectNode merged = params.deepCopy();
        merged.remove("override");
        params.path("override").fields().forEachRemaining(e -> merged.set(e.getKey(), e.getValue()));
        return merged;
    }

    /** Merges desired params over existing ones, keeping an operator override. */
    static JsonNode mergeParams(JsonNode existing, Map<String, Object> desired) {
        ObjectNode n = RunStore.JSON.valueToTree(desired);
        if (existing != null && existing.path("override").isObject()) {
            n.set("override", existing.path("override"));
        }
        return n;
    }
}
