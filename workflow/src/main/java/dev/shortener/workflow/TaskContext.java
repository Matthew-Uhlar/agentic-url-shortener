package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.nio.file.Path;
import java.util.Map;

/**
 * Everything a task may read: its run, its own row, the outputs of its dependencies
 * (only those, so lineage is explicit), its attempt and a private work directory that
 * survives crashes.
 */
public record TaskContext(RunRecord run, Scenario scenario, TaskRecord task, int attempt, boolean recovering,
                          Path workDir, Map<String, JsonNode> deps, Map<String, String> depSha256, String leaseToken) {

    public JsonNode dep(String key) {
        JsonNode n = deps.get(key);
        if (n == null) {
            throw new IllegalStateException("task " + task.key() + " has no dependency " + key);
        }
        return n;
    }

    /** Params with any operator override applied. */
    public JsonNode params() {
        return task.params();
    }
}
