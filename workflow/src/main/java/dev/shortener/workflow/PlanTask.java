package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import org.springframework.stereotype.Component;

/**
 * Planning: turns the design into implementation tasks. A replay directory supplies
 * {@code plan.json}; a single fixture file becomes one task over every target path.
 * Exit gate: ids valid, dependencies known and acyclic, target paths disjoint and inside
 * the scenario's. Each entry carries its fixture's digest, so a changed fixture changes
 * only its own task's input. The store expands the graph from this output.
 */
@Component
class PlanTask implements TaskHandler {
    @Override
    public String kind() {
        return "plan";
    }

    @Override
    public TaskOutcome run(TaskContext ctx) throws Exception {
        JsonNode design = ctx.dep("design");
        Path source = Path.of(design.path("replaySource").asText());
        List<String> allowed = new ArrayList<>();
        design.path("targetPaths").forEach(n -> allowed.add(n.asText()));
        List<Map<String, Object>> entries = new ArrayList<>();
        Map<String, Object> output = RunStore.map("tasks", entries, "source",
                Files.isDirectory(source) ? "recorded plan.json (replay)" : "single fixture");
        if (Files.isDirectory(source)) {
            Path planFile = source.resolve("plan.json");
            if (!Files.isRegularFile(planFile)) {
                return new TaskOutcome.Failed("replay directory has no plan.json");
            }
            byte[] planBytes = Files.readAllBytes(planFile);
            JsonNode plan = Contracts.readEvidence(planBytes);
            output.put("planSha256", Digests.sha256(planBytes));
            if (ctx.scenario().generated()) {
                if (!ctx.scenario().sourceDigest("planSha256").equals(output.get("planSha256"))
                        || !ctx.scenario().sourceDigest("briefSha256").equals(plan.path("briefSha256").asText())) {
                    return new TaskOutcome.Failed("Source plan does not match the confirmed brief");
                }
                output.put("source", ctx.scenario().sourceDigest("origin"));
                output.put("briefSha256", plan.path("briefSha256").asText());
            }
            for (String key : List.of("provenance", "replanNote")) {
                if (plan.path(key).isTextual()) {
                    output.put(key, ReplayProposalTask.printable(plan.path(key).textValue(), 1000));
                }
            }
            if (design.has("acceptance")) output.put("acceptance", design.get("acceptance"));
            for (JsonNode t : plan.path("tasks")) {
                Map<String, Object> e = RunStore.map("id", t.path("id").asText(),
                        "dependsOn", RunStore.JSON.convertValue(t.path("dependsOn").isArray() ? t.path("dependsOn") : RunStore.JSON.createArrayNode(), List.class),
                        "targetPaths", RunStore.JSON.convertValue(t.path("targetPaths"), List.class),
                        "stage", t.path("stage").asText("implementation"));
                if (t.path("title").isTextual()) {
                    e.put("title", ReplayProposalTask.printable(t.path("title").textValue(), 300));
                }
                String id = String.valueOf(e.get("id"));
                if (id.matches(TaskGraph.PLAN_ID)) {
                    if (ctx.scenario().generated()) e.put("expectedSha256", t.path("sha256").asText());
                    e.put("fixture", source.resolve("tasks").resolve(id + ".json").toString());
                }
                entries.add(e);
            }
        } else {
            entries.add(RunStore.map("id", "main", "dependsOn", List.of(), "targetPaths", allowed, "fixture", source.toString()));
        }
        String why = TaskGraph.planRefusal(entries, allowed);
        if (why != null) {
            return new TaskOutcome.Failed(why);
        }
        for (Map<String, Object> e : entries) {
            Path fixture = Path.of((String) e.get("fixture"));
            if (!Files.isRegularFile(fixture)) {
                return new TaskOutcome.Failed("plan task " + e.get("id") + " has no proposal fixture");
            }
            e.put("fixtureSha256", Digests.sha256(fixture));
            if (ctx.scenario().generated() && !e.get("fixtureSha256").equals(e.get("expectedSha256"))) {
                return new TaskOutcome.Failed("Generated task changed after intake");
            }
        }
        return new TaskOutcome.Success(output);
    }
}
