package dev.shortener.workflow;

import java.time.OffsetDateTime;
import java.util.UUID;

/** A snapshot of one workflow_run row. */
public record RunRecord(UUID id, String scenario, String requirementText, String requirementSha256,
                        String fixturePath, String worker, State state, long version,
                        String patchSha256, String candidateSha256, String evidenceSha256,
                        String baseCommit, String candidateCommit, String failureReason,
                        OffsetDateTime createdAt, boolean demoMode, int planRevision, boolean stopRequested,
                        String stopReason, OffsetDateTime budgetFrom, String scenarioDir, String scenarioSpec,
                        String clarification) {

    public Scenario spec() {
        return Scenario.fromJson(scenarioSpec, scenarioDir == null ? null : java.nio.file.Path.of(scenarioDir));
    }
}
