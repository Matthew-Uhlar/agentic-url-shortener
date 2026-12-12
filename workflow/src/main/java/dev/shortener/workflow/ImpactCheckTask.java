package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import org.springframework.stereotype.Component;

/**
 * Brownfield, after verification: runs the trusted {@code scenarios/impact-check.py} against
 * the verifier's receipt and keeps its JSON report as a run artifact (it goes into the
 * evidence manifest both approvals bind). Exit 0 is required: the prediction's digest is the
 * pinned one and it was committed before any implementation was authored. A prediction that
 * does not match the actual change is reported (match false), never failed: accuracy is
 * evidence, not a gate. Git history for the ordering check comes from the scenario's checkout.
 */
@Component
class ImpactCheckTask implements TaskHandler {
    static final String SCRIPT = "scenarios/impact-check.py";
    private final WorkflowSettings settings;
    private final RunStore store;

    ImpactCheckTask(WorkflowSettings settings, RunStore store) {
        this.settings = settings;
        this.store = store;
    }

    @Override
    public String kind() {
        return "impact-check";
    }

    @Override
    public TaskOutcome run(TaskContext ctx) throws Exception {
        JsonNode predicted = ctx.dep("impact-prediction");
        JsonNode test = ctx.dep("test");
        Path script = settings.verifierRoot().resolve(SCRIPT);
        if (!Files.isRegularFile(script)) {
            return new TaskOutcome.Blocked("impact check not installed at " + script);
        }
        Files.createDirectories(ctx.workDir());
        Path report = ctx.workDir().resolve("impact-check.json");
        Path dir = ctx.scenario().dir();
        Processes.Result r = Processes.run(List.of("python3", "-I", script.toString(), dir.toString(),
                        "--receipt", test.path("receiptPath").asText()), dir,
                Map.of("PATH", "/usr/bin:/bin", "LC_ALL", "C"), null, java.time.Duration.ofMinutes(2), report, null);
        if (r.timedOut()) {
            return new TaskOutcome.Blocked("impact check timed out");
        }
        JsonNode rep;
        try {
            rep = RunStore.JSON.readTree(Files.readString(report));
        } catch (Exception e) {
            return new TaskOutcome.Failed("impact check wrote no JSON report (exit " + r.exit() + ")");
        }
        if (!predicted.path("sha256").asText().equals(rep.path("predictionSha256").asText())) {
            return new TaskOutcome.Failed("impact check read another prediction than the one recorded before implementation");
        }
        Map<String, Object> out = RunStore.map("reportPath", report.toString(), "reportSha256", Digests.sha256(report),
                "genuinePreEdit", rep.path("genuinePreEdit").asBoolean(false), "match", rep.path("match").asBoolean(false),
                "existingFilesMatch", rep.path("existingFilesMatch").asBoolean(false),
                "newFilesMatch", rep.path("newFilesMatch").asBoolean(false),
                "predictionCommittedAt", rep.path("predictionCommittedAt").asText(""),
                "firstImplementationAuthoredAt", rep.path("firstImplementationAuthoredAt").asText(""));
        if (r.exit() != 0 || !rep.path("genuinePreEdit").asBoolean(false)) {
            return new TaskOutcome.Failed("impact prediction is not a genuine pre-edit prediction (exit " + r.exit() + "): " + out);
        }
        store.event(ctx.run().id(), "workflow", "IMPACT_CHECKED", ctx.run().state(), ctx.run().state(),
                RunStore.map("match", rep.path("match").asBoolean(false), "existingFilesMatch", rep.path("existingFilesMatch").asBoolean(false),
                        "newFilesMatch", rep.path("newFilesMatch").asBoolean(false), "reportSha256", Digests.sha256(report)));
        return new TaskOutcome.Success(out);
    }
}
