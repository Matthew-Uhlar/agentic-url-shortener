package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import org.springframework.stereotype.Component;

/**
 * Documentation stage: a change note that records what changed and why, with the
 * decision lineage (requirement, answer, plan entries, proposal digests, verifier
 * receipt). It becomes part of the evidence manifest the reviewers approve.
 */
@Component
class ChangeNoteTask implements TaskHandler {
    @Override
    public String kind() {
        return "change-note";
    }

    @Override
    public TaskOutcome run(TaskContext ctx) throws Exception {
        JsonNode req = ctx.dep("requirements");
        JsonNode design = ctx.dep("design");
        JsonNode test = ctx.dep("test");
        StringBuilder md = new StringBuilder();
        md.append("# Change note: ").append(ctx.scenario().id()).append("\n\n");
        md.append("- Requirement: `").append(req.path("fixture").asText()).append("` sha256 ").append(req.path("requirementSha256").asText()).append('\n');
        if (design.path("answer").isTextual()) {
            md.append("- Clarification answer: `").append(design.path("answer").asText()).append("`\n");
        }
        md.append("- Worker: ").append(ctx.run().worker()).append('\n');
        md.append("- Plan: ").append(ctx.dep("plan").path("tasks").size()).append(" implementation task(s)\n");
        for (JsonNode part : ctx.dep("integrate").path("parts")) {
            md.append("  - ").append(part.path("task").asText()).append(" (").append(part.path("source").asText())
                    .append(") proposal sha256 ").append(part.path("proposalSha256").asText()).append('\n');
        }
        md.append("- Verifier: `").append(design.path("verifier").asText()).append("` verdict ").append(test.path("verdict").asText())
                .append(", receipt sha256 ").append(test.path("evidenceSha256").asText()).append('\n');
        md.append("- Files:\n");
        test.path("admittedFiles").fields().forEachRemaining(e ->
                md.append("  - `").append(e.getKey()).append("` sha256 ").append(e.getValue().path("sha256").asText()).append('\n'));
        md.append("\nAcceptance:\n");
        if (design.has("analysisSource")) {
            md.append("Source: ").append(design.path("analysisSource").asText()).append('\n');
        }
        (design.has("acceptance") ? design.path("acceptance") : req.path("acceptance"))
                .forEach(a -> md.append("- ").append(a.asText()).append('\n'));
        Files.createDirectories(ctx.workDir());
        Path note = ctx.workDir().resolve("CHANGE-NOTE.md");
        byte[] bytes = md.toString().getBytes(StandardCharsets.UTF_8);
        Files.write(note, bytes);
        return new TaskOutcome.Success(RunStore.map("notePath", note.toString(), "noteSha256", Digests.sha256(bytes)));
    }
}
