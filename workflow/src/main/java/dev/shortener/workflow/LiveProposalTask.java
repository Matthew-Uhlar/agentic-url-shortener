package dev.shortener.workflow;

import org.springframework.stereotype.Component;

/**
 * Implementation, live. The engine never calls a model provider or runs a command that
 * could: live proposals are produced only by the gated, federated GitHub workflow and
 * enter a run as recorded, digest-bound fixtures. So this handler always reports
 * Unavailable, and a scenario that asks for live falls back to its replayed proposal at
 * once. It exists to exercise and record the fallback path (Codex review of PR 20).
 */
@Component
class LiveProposalTask implements TaskHandler {
    @Override
    public String kind() {
        return "live-proposal";
    }

    @Override
    public TaskOutcome run(TaskContext ctx) {
        return new TaskOutcome.Unavailable("live proposals are not run by the engine; using the recorded replay");
    }
}
