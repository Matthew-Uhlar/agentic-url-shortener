package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import org.springframework.stereotype.Component;

/**
 * Requirements stage. Exit gate: the requirement bound at submission is non-empty and
 * names its fixture on the first line. Extracts the acceptance lines for later stages
 * and binds a recorded requirements analysis (replay/requirements.json) when the
 * scenario has one.
 */
@Component
class RequirementsTask implements TaskHandler {
    @Override
    public String kind() {
        return "requirements";
    }

    @Override
    public TaskOutcome run(TaskContext ctx) throws Exception {
        String text = ctx.run().requirementText();
        String fixture = ctx.scenario().fixtureId(text);
        if (fixture.isEmpty() || !fixture.matches("^[a-z0-9][a-z0-9.-]{0,79}$")) {
            return new TaskOutcome.Failed("requirement's first line must name its fixture");
        }
        List<String> acceptance = text.lines().map(String::strip).filter(l -> l.startsWith("- ") || l.startsWith("Add exactly"))
                .map(l -> ReplayProposalTask.printable(l, 300)).limit(50).toList();
        Map<String, Object> out = RunStore.map("fixture", fixture, "requirementSha256", ctx.run().requirementSha256(),
                "acceptance", acceptance);
        if (ctx.scenario().generated()) {
            Scenario s = ctx.scenario();
            Path brief = s.defaultReplay().resolve("brief.json");
            if (!Files.isRegularFile(brief) || !Digests.sha256(brief).equals(s.sourceDigest("briefSha256"))) {
                return new TaskOutcome.Failed("Confirmed source brief changed or missing");
            }
            JsonNode input = Contracts.readEvidence(Files.readAllBytes(brief));
            out.put("analysisSha256", s.sourceDigest("briefSha256"));
            out.put("analysisSource", s.sourceDigest("origin"));
            out.put("submittedRequest", input.path("request").asText());
            out.put("resolvedDecisions", input.path("decisions"));
            out.put("normalizedProblem", input.path("summary").asText());
            out.put("engineeringContext", s.kind());
            out.put("requirementClarity", "confirmed");
        }
        String request = ctx.scenario().submittedRequest();
        if (request != null) {
            out.put("submittedRequest", request);
            out.put("submittedRequestSha256", RequirementIntake.sha(request));
            out.put("normalizedProfile", RequirementIntake.normalize(request, ctx.scenario().id()));
            out.put("intakeSource", "bounded deterministic vocabulary");
            out.put("engineeringContext", ctx.scenario().kind().equals("greenfield") ? "greenfield" : "brownfield");
            out.put("requirementClarity", ctx.scenario().hasClarification() ? "ambiguous" : "well-defined");
        }
        Path source = ctx.scenario().defaultReplay();
        Path recorded = source != null && Files.isDirectory(source) ? source.resolve("requirements.json")
                : ctx.scenario().dir() != null ? ctx.scenario().dir().resolve("replay/requirements.json") : null;
        if (recorded != null && Files.exists(recorded, java.nio.file.LinkOption.NOFOLLOW_LINKS)) {
            RecordedRequirements.add(recorded, null, out);
        }
        return new TaskOutcome.Success(out);
    }
}
