package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.util.Objects;

/** The same supporting evidence must be available at release, both decisions and promotion. */
final class ReleaseEvidence {
    private ReleaseEvidence() {}

    static final class BindingException extends IOException {
        BindingException(String message) {
            super(message);
        }
    }

    static JsonNode boundJson(Path path, String expected, String description) throws IOException {
        if (!Files.isRegularFile(path, LinkOption.NOFOLLOW_LINKS)) {
            throw new BindingException(description + " is missing");
        }
        byte[] bytes = Files.readAllBytes(path);
        if (!Digests.sha256(bytes).equals(expected)) {
            throw new BindingException(description + " changed after it was bound");
        }
        return Contracts.readEvidence(bytes);
    }

    static String supportingProblem(JsonNode manifest, JsonNode receipt, Scenario scenario, String selectedAnswer)
            throws IOException {
        String note = artifactProblem(manifest.path("changeNote"), "change note");
        if (note != null) return note;
        if (manifest.has("impactCheck") || manifest.path("lineage").has("impact-check")) {
            String impact = artifactProblem(manifest.path("impactCheck"), "impact report");
            if (impact != null) return impact;
        }

        JsonNode schema = receipt.path("schema");
        if (!schema.isInt() || (schema.intValue() != 1 && schema.intValue() != 2)) {
            return "unknown verifier receipt schema";
        }
        if ((manifest.has("answer") && !manifest.get("answer").isTextual())
                || !Objects.equals(selectedAnswer, manifest.path("answer").textValue())) {
            return "release manifest names a different clarification answer";
        }
        if (manifest.has("revisedRequirementSha256") && !manifest.get("revisedRequirementSha256").isTextual()) {
            return "release manifest contains an invalid revised requirement digest";
        }
        String claimed = manifest.path("revisedRequirementSha256").textValue();
        if (selectedAnswer == null || schema.intValue() == 1) {
            // Older schema-1 demos had no separately verified requirement and wrote an empty string.
            return claimed == null || claimed.isEmpty() ? null : "receipt does not bind a revised requirement";
        }
        String verified = receipt.path("revisedRequirementSha256").textValue();
        if (!selectedAnswer.equals(receipt.path("answer").textValue()) || !Digests.isDigest(verified) || !verified.equals(claimed)) {
            return "release requirement or answer differs from the verifier receipt";
        }
        Path revised = scenario.replaySource(selectedAnswer).resolve("requirements.json");
        return matches(revised, verified) ? null : "revised requirement is missing or changed since verification";
    }

    private static String artifactProblem(JsonNode artifact, String description) throws IOException {
        String path = artifact.path("path").textValue();
        String sha = artifact.path("sha256").textValue();
        if (path == null || path.isBlank() || !Digests.isDigest(sha) || !matches(Path.of(path), sha)) {
            return description + " is missing or changed since it was bound";
        }
        return null;
    }

    private static boolean matches(Path path, String sha) throws IOException {
        return Files.isRegularFile(path, LinkOption.NOFOLLOW_LINKS) && Digests.sha256(path).equals(sha);
    }
}
