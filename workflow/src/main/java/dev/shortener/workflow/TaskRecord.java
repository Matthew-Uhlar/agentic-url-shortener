package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.util.List;
import java.util.UUID;

/** A snapshot of one task row. */
public record TaskRecord(UUID runId, String key, Stage stage, String kind, String fallbackKind, boolean usingFallback,
                         List<String> dependsOn, JsonNode params, int maxAttempts, int seq, Status status,
                         String inputSha256, JsonNode output, String outputSha256, int planRevision) implements TaskOrder.Node {

    public enum Status { PENDING, RUNNING, SUCCEEDED, FAILED, WAITING, SUPERSEDED }

    public enum Stage { REQUIREMENTS, DESIGN, IMPLEMENTATION, TESTING, DOCUMENTATION, RELEASE_READINESS, RELEASE }

    /** The handler this task runs now. */
    public String handler() {
        return usingFallback && fallbackKind != null ? fallbackKind : kind;
    }

    /** Dependencies that order this task but are not part of its input digest (it carries its slice in params). */
    public List<String> orderOnly() {
        java.util.List<String> out = new java.util.ArrayList<>();
        params.path("orderOnly").forEach(n -> out.add(n.asText()));
        return out;
    }

    /** The run state in which this task may run. */
    public State runsIn() {
        return switch (key) {
            case "promote" -> State.APPROVED;
            case "smoke" -> State.PROMOTED;
            default -> State.EXECUTING;
        };
    }
}
