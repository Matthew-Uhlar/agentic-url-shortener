package dev.shortener.workflow;

import java.util.Map;

/**
 * What a task reports.
 * <ul>
 *   <li>{@code Success}: the task's exit gate passed; its output feeds its dependents.</li>
 *   <li>{@code Rejected}: the candidate itself is wrong (verifier or policy); the run is REJECTED.</li>
 *   <li>{@code Blocked}: infrastructure could not finish; retried with backoff up to the task's limit,
 *       then the fallback handler takes over if there is one, else the run FAILS.</li>
 *   <li>{@code Unavailable}: this handler cannot run here at all (no live command); the fallback takes over at once.</li>
 *   <li>{@code Failed}: a broken invariant; the run FAILS.</li>
 *   <li>{@code Waiting}: a human gate; the run waits for a person (clarification).</li>
 *   <li>{@code RolledBack}: smoke failed after promotion and the handler restored the previous ref.</li>
 * </ul>
 */
public sealed interface TaskOutcome {
    record Success(Map<String, Object> output, Map<String, Object> runUpdates) implements TaskOutcome {
        public Success(Map<String, Object> output) {
            this(output, Map.of());
        }
    }

    record Rejected(String reason, Map<String, Object> output) implements TaskOutcome {}

    record Blocked(String reason) implements TaskOutcome {}

    record Unavailable(String reason) implements TaskOutcome {}

    record Failed(String reason) implements TaskOutcome {}

    /** Git proves the effect, but the current authority cannot certify the SQL promotion. */
    record ReconciliationRequired(String reason, Map<String, Object> output) implements TaskOutcome {}

    record Waiting(String reason) implements TaskOutcome {}

    record RolledBack(String reason, String fromCommit, String toCommit, Map<String, Object> output) implements TaskOutcome {}
}
