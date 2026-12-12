package dev.shortener.workflow;

/**
 * Test hook for the kill-and-resume tests: halts the JVM (no shutdown hooks, no
 * finally blocks, like {@code kill -9}) at a named point. Active only when both
 * {@code WORKFLOW_TEST_HOOKS=enabled} and {@code WORKFLOW_CRASH_AT=<point>} are set.
 */
public final class CrashPoint {
    private CrashPoint() {}

    public static void at(String point) {
        if ("enabled".equals(System.getenv("WORKFLOW_TEST_HOOKS")) && point.equals(System.getenv("WORKFLOW_CRASH_AT"))) {
            System.out.flush();
            Runtime.getRuntime().halt(137);
        }
    }

    /**
     * Fault injection: the database refuses to record task {@code key}'s result, as if the
     * connection dropped right after the side effect. Active only with test hooks enabled
     * and {@code WORKFLOW_FAIL_RECORD_AT=<key>}.
     */
    public static void failRecord(String key) {
        if ("enabled".equals(System.getenv("WORKFLOW_TEST_HOOKS")) && key.equals(System.getenv("WORKFLOW_FAIL_RECORD_AT"))) {
            throw new org.springframework.dao.DataAccessResourceFailureException("injected: database unavailable while recording " + key);
        }
    }
}
