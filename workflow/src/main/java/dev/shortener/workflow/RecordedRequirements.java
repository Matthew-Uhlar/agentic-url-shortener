package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/** Expose the recorded analysis consumed by a replay, not a claim of live generation. */
final class RecordedRequirements {
    private RecordedRequirements() {}

    static void add(Path file, String answer, Map<String, Object> out) throws IOException {
        if (!Files.isRegularFile(file, LinkOption.NOFOLLOW_LINKS)) {
            throw new IOException("recorded requirements must be a regular file");
        }
        byte[] bytes = Files.readAllBytes(file);
        JsonNode analysis = Contracts.readEvidence(bytes);
        if (answer != null && !answer.equals(analysis.path("answer").textValue())) {
            throw new IOException("recorded analysis names a different clarification answer");
        }
        out.put("analysisSha256", Digests.sha256(bytes));
        out.put("analysisSource", "recorded replay (not live generation)");
        for (String key : List.of("status", "intent", "normalizedProblem", "provenance")) {
            if (analysis.path(key).isTextual()) {
                out.put(key, ReplayProposalTask.printable(analysis.path(key).textValue(), 1000));
            }
        }
        if (analysis.has("acceptanceCriteria")) {
            JsonNode criteria = analysis.get("acceptanceCriteria");
            if (!criteria.isArray() || criteria.isEmpty() || criteria.size() > 50) {
                throw new IOException("recorded acceptance criteria must be a nonempty array of at most 50 strings");
            }
            List<String> values = new ArrayList<>();
            for (JsonNode c : criteria) {
                if (!c.isTextual() || c.textValue().isBlank() || c.textValue().length() > 1000
                        || values.contains(c.textValue())) {
                    throw new IOException("invalid or duplicate recorded acceptance criterion");
                }
                values.add(c.textValue());
            }
            out.put("acceptance", values);
        } else if (answer != null) {
            throw new IOException("answer-specific recorded analysis has no acceptance criteria");
        }
    }
}
