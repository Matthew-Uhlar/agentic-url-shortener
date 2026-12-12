package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import org.springframework.stereotype.Component;

/**
 * Brownfield, before any implementation task: records the scenario's pre-edit impact
 * prediction (design.json {@code codebaseReasoning.impactPrediction}) in the run. The file's
 * digest must equal the one pinned in design.json; the event log then shows the digest and
 * the time it was recorded, ahead of every implementation attempt (implementation tasks are
 * ordered after this one). {@link ImpactCheckTask} compares it with the change after verification.
 */
@Component
class ImpactPredictionTask implements TaskHandler {
    private final RunStore store;

    ImpactPredictionTask(RunStore store) {
        this.store = store;
    }

    @Override
    public String kind() {
        return "impact-prediction";
    }

    /** The scenario's pinned impact prediction, or null when it has none. */
    static JsonNode pin(Scenario s) throws java.io.IOException {
        Path replay = s.defaultReplay();
        if (replay == null || !Files.isRegularFile(replay.resolve("design.json"))) {
            return null;
        }
        JsonNode pin = RunStore.JSON.readTree(Files.readString(replay.resolve("design.json")))
                .path("codebaseReasoning").path("impactPrediction");
        return pin.path("file").isTextual() && pin.path("sha256").isTextual() ? pin : null;
    }

    @Override
    public TaskOutcome run(TaskContext ctx) throws Exception {
        JsonNode pin = pin(ctx.scenario());
        if (pin == null) {
            return new TaskOutcome.Failed("the scenario names no impact prediction");
        }
        Path file = ctx.scenario().resolve(pin.path("file").asText());
        if (!Files.isRegularFile(file) || !Digests.sha256(file).equals(pin.path("sha256").asText())) {
            return new TaskOutcome.Failed("impact prediction " + pin.path("file").asText() + " does not match the digest pinned in design.json");
        }
        RunRecord run = ctx.run();
        store.event(run.id(), "workflow", "IMPACT_PREDICTION_RECORDED", run.state(), run.state(),
                RunStore.map("file", pin.path("file").asText(), "sha256", pin.path("sha256").asText(),
                        "recordedAt", Instant.now().toString()));
        return new TaskOutcome.Success(RunStore.map("file", pin.path("file").asText(), "sha256", pin.path("sha256").asText()));
    }
}
