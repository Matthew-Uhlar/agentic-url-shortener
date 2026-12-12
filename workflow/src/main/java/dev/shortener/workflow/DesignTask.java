package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Map;
import org.springframework.stereotype.Component;

/**
 * Design stage. Exit gate: the proposal source for the chosen answer, the verifier and
 * every target path are fixed and inside policy. A per-answer {@code verifier.json}
 * may name a different trusted verifier for that answer.
 */
@Component
class DesignTask implements TaskHandler {
    @Override
    public String kind() {
        return "design";
    }

    @Override
    public TaskOutcome run(TaskContext ctx) throws Exception {
        Scenario s = ctx.scenario();
        String answer = ctx.deps().containsKey("clarify") ? ctx.dep("clarify").path("answer").asText() : null;
        Path source = s.replaySource(answer);
        if (!Files.exists(source)) {
            return new TaskOutcome.Failed("replay source missing for answer " + answer);
        }
        String verifier = s.verifier();
        Path override = Files.isDirectory(source) ? source.resolve("verifier.json") : null;
        if (override != null && Files.isRegularFile(override)) {
            JsonNode v = RunStore.JSON.readTree(Files.readAllBytes(override));
            verifier = v.path("verifier").asText();
            if (Contracts.profile(verifier, s.id()) != Contracts.Profile.CONTRACT_LIB_V2) {
                return new TaskOutcome.Failed("per-answer verifier " + verifier + " is not a pinned entry point of this scenario");
            }
        }
        for (String p : s.targetPaths()) {
            String why = Policy.patternRefusal(p, s.targetPaths());
            if (why != null) {
                return new TaskOutcome.Failed(why);
            }
        }
        Map<String, Object> out = RunStore.map("answer", answer, "replaySource", source.toString(), "verifier", verifier,
                "targetPaths", s.targetPaths(), "smoke", s.smoke(), "fixture", ctx.dep("requirements").path("fixture").asText());
        JsonNode requirement = ctx.dep("requirements");
        for (String key : java.util.List.of("acceptance", "analysisSha256", "analysisSource",
                "status", "intent", "normalizedProblem", "provenance", "submittedRequest",
                "submittedRequestSha256", "normalizedProfile", "intakeSource", "engineeringContext", "requirementClarity")) {
            if (requirement.has(key)) out.put(key, requirement.get(key));
        }
        Path selected = Files.isDirectory(source) ? source.resolve("requirements.json") : null;
        if (answer != null && selected != null && Files.exists(selected, java.nio.file.LinkOption.NOFOLLOW_LINKS)) {
            RecordedRequirements.add(selected, answer, out);
        }
        Path recorded = Files.isDirectory(source) ? source.resolve("design.json") : null;
        if (recorded != null && Files.isRegularFile(recorded)) {
            out.put("designSha256", Digests.sha256(recorded));
        }
        return new TaskOutcome.Success(out);
    }
}
