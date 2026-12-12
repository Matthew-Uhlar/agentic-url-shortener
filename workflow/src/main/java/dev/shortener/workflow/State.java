package dev.shortener.workflow;

/**
 * Run states: the coarse view a person acts on. The task rows hold the detail.
 * RECEIVED, PLANNED, PROPOSED and VERIFIED belong to the V1 linear pipeline and appear
 * only on runs created before the task graph (V3); new runs never enter them.
 * The database trigger in V5__task_graph.sql enforces the same graph.
 */
public enum State {
    RECEIVED, PLANNED, PROPOSED, VERIFIED, EXECUTING, AWAITING_CLARIFICATION, AWAITING_TECHNICAL_REVIEW,
    AWAITING_OWNER_APPROVAL, APPROVED, PROMOTED, STOPPED, ROLLED_BACK, REJECTED, FAILED;

    public boolean terminal() {
        return this == ROLLED_BACK || this == REJECTED || this == FAILED;
    }

    /** Waiting for a person: an approval, a clarification, or a resume after a safe stop. */
    public boolean waitingForPerson() {
        return this == AWAITING_TECHNICAL_REVIEW || this == AWAITING_OWNER_APPROVAL || this == AWAITING_CLARIFICATION
                || this == STOPPED;
    }

    /** Stopped runs require an explicit resume before a new plan can start. */
    public boolean replannable() {
        return this == EXECUTING || this == AWAITING_CLARIFICATION || this == AWAITING_TECHNICAL_REVIEW
                || this == AWAITING_OWNER_APPROVAL || this == APPROVED || this == REJECTED;
    }

    /** Position in the approval order, for "early" versus "out of order" refusals. */
    int approvalOrder() {
        return switch (this) {
            case AWAITING_TECHNICAL_REVIEW -> 1;
            case AWAITING_OWNER_APPROVAL -> 2;
            case APPROVED, PROMOTED, ROLLED_BACK, REJECTED, FAILED -> 3;
            default -> 0;
        };
    }
}
