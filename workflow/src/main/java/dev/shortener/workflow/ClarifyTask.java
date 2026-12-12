package dev.shortener.workflow;

import org.springframework.stereotype.Component;

/** Human gate: waits until a person records an answer with {@code clarify}. */
@Component
class ClarifyTask implements TaskHandler {
    @Override
    public String kind() {
        return "clarify";
    }

    @Override
    public TaskOutcome run(TaskContext ctx) {
        String answer = ctx.run().clarification();
        if (answer == null) {
            return new TaskOutcome.Waiting("needs an answer: " + ctx.scenario().question() + " " + ctx.scenario().answers());
        }
        if (!ctx.scenario().answers().contains(answer)) {
            return new TaskOutcome.Failed("answer is not one the scenario offers");
        }
        return new TaskOutcome.Success(RunStore.map("question", ctx.scenario().question(), "answer", answer));
    }
}
