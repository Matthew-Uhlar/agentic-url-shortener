package dev.shortener.workflow;

import org.springframework.stereotype.Component;

/** Accept the workspace adapter's sealed output. A failed generation never falls back to replay. */
@Component
class LiveProposalTask implements TaskHandler {
    @Override
    public String kind() {
        return "live-proposal";
    }

    @Override
    public TaskOutcome run(TaskContext ctx) throws Exception {
        if (ctx.scenario().generated()) {
            if (ctx.params().has("override")) {
                return new TaskOutcome.Failed("Reconfirm the brief to change generated work.");
            }
            return ReplayProposalTask.load(ctx, ctx.scenario().sourceDigest("origin"));
        }
        return new TaskOutcome.Unavailable("live proposals are not run by the engine; using the recorded replay");
    }
}
