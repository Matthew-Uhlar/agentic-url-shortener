package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.TreeSet;
import org.springframework.stereotype.Component;

/**
 * The join after parallel implementation. One part passes through byte for byte; several
 * parts must touch disjoint files and are combined into one proposal (diffs concatenated
 * in task order). Exit gate: every part's private copy still has its bound digest.
 */
@Component
class IntegrateTask implements TaskHandler {
    @Override
    public String kind() {
        return "integrate";
    }

    @Override
    public TaskOutcome run(TaskContext ctx) throws Exception {
        TreeMap<String, JsonNode> parts = new TreeMap<>(ctx.deps());
        if (parts.isEmpty()) {
            return new TaskOutcome.Failed("nothing to integrate");
        }
        TreeSet<String> claimed = new TreeSet<>();
        List<byte[]> bodies = new ArrayList<>();
        List<Map<String, Object>> lineage = new ArrayList<>();
        for (var e : parts.entrySet()) {
            Path copy = Path.of(e.getValue().path("proposalPath").asText());
            byte[] bytes = Files.readAllBytes(copy);
            if (!Digests.sha256(bytes).equals(e.getValue().path("proposalSha256").asText())) {
                return new TaskOutcome.Failed(e.getKey() + "'s proposal changed on disk after it was bound");
            }
            for (JsonNode t : e.getValue().path("touched")) {
                if (!claimed.add(t.asText())) {
                    return new TaskOutcome.Rejected("parallel tasks both changed " + t.asText(), RunStore.map("task", e.getKey()));
                }
            }
            bodies.add(bytes);
            lineage.add(RunStore.map("task", e.getKey(), "proposalSha256", e.getValue().path("proposalSha256").asText(),
                    "source", e.getValue().path("source").asText()));
        }
        byte[] combined;
        String answer = ctx.run().clarification();
        if (bodies.size() == 1 && answer == null) {
            combined = bodies.get(0);
        } else {
            // A clarified run's whole proposal always names its requirement, answer and the
            // revised requirement it was built for (contract-lib admission refuses it otherwise).
            ObjectNode merged = RunStore.JSON.createObjectNode();
            StringBuilder diff = new StringBuilder();
            List<String> models = new ArrayList<>();
            for (byte[] b : bodies) {
                JsonNode p = RunStore.JSON.readTree(b);
                merged.put("fixture", p.path("fixture").asText());
                String d = p.path("candidateDiff").asText();
                diff.append(d.endsWith("\n") ? d : d + "\n");
                models.add(p.path("model").asText(""));
            }
            merged.put("requirementSha256", ctx.run().requirementSha256());
            if (ctx.scenario().generated()) {
                merged.put("briefSha256", ctx.scenario().sourceDigest("briefSha256"));
            }
            if (answer != null) {
                merged.put("answer", answer);
                Path revised = ctx.scenario().replaySource(answer).resolve("requirements.json");
                if (Files.isRegularFile(revised)) {
                    merged.put("revisedRequirementSha256", Digests.sha256(revised));
                }
            }
            merged.put("model", String.join(", ", new TreeSet<>(models)));
            merged.put("provenance", "integrated by the workflow from " + parts.keySet());
            merged.put("candidateDiff", diff.toString());
            combined = (RunStore.json(merged) + "\n").getBytes(StandardCharsets.UTF_8);
        }
        Files.createDirectories(ctx.workDir());
        Path out = ctx.workDir().resolve("proposal.json");
        Files.write(out, combined);
        return new TaskOutcome.Success(RunStore.map("proposalPath", out.toString(), "proposalSha256", Digests.sha256(combined),
                "parts", lineage, "files", List.copyOf(claimed)));
    }
}
