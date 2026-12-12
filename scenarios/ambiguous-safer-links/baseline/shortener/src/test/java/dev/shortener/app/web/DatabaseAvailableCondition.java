package dev.shortener.app.web;

import org.junit.jupiter.api.extension.ConditionEvaluationResult;
import org.junit.jupiter.api.extension.ExecutionCondition;
import org.junit.jupiter.api.extension.ExtensionContext;

/**
 * Skips database-backed tests when neither {@code SHORTENER_DB_URL} nor {@code WORKFLOW_DB_URL}
 * is set. Evaluated before the Spring context loads, so an unconfigured machine reports the
 * tests as skipped instead of failing on a connection error.
 */
public class DatabaseAvailableCondition implements ExecutionCondition {

    static final String[] URL_VARIABLES = {"SHORTENER_DB_URL", "WORKFLOW_DB_URL"};

    @Override
    public ConditionEvaluationResult evaluateExecutionCondition(ExtensionContext context) {
        for (String variable : URL_VARIABLES) {
            String value = System.getenv(variable);
            if (value != null && !value.isBlank()) {
                return ConditionEvaluationResult.enabled(variable + " is set");
            }
        }
        return ConditionEvaluationResult.disabled(
                "no database configured: set SHORTENER_DB_URL or run via tools/with-postgres.sh");
    }
}
