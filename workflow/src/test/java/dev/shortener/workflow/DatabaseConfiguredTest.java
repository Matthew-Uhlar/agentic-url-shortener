package dev.shortener.workflow;

import static org.junit.jupiter.api.Assertions.assertFalse;

import org.junit.jupiter.api.Test;

/** In CI (WORKFLOW_DB_REQUIRED=1) the database tests must not be skipped silently. */
class DatabaseConfiguredTest {
    @Test
    void databaseIsConfiguredWhenRequired() {
        String url = System.getenv("WORKFLOW_DB_URL");
        boolean required = "1".equals(System.getenv("WORKFLOW_DB_REQUIRED"));
        assertFalse(required && (url == null || url.isBlank()),
                "WORKFLOW_DB_REQUIRED=1 but WORKFLOW_DB_URL is unset; run through tools/with-postgres.sh");
    }
}
