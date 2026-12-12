package dev.shortener.workflow;

/**
 * One kind of task. Implementations must be safe to call again for the same attempt
 * after a crash ({@code ctx.recovering()}): they reconcile what the earlier call did
 * (adopt a finished receipt, see a ref already moved) or redo work with no outside
 * effect. They never repeat an outside effect.
 */
public interface TaskHandler {
    String kind();

    /** Pure handlers have no outside effect: a result for the same input digest may be reused. */
    default boolean pure() {
        return true;
    }

    TaskOutcome run(TaskContext ctx) throws Exception;
}
