package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.regex.Pattern;
import org.springframework.stereotype.Component;

/**
 * Testing stage, policy half: a thin static check of the admitted files for APIs a
 * generated change should not use (process execution, reflection, raw sockets, script
 * engines, exiting the JVM). It runs in parallel with the change note. A scenario may
 * replace the list. Exit gate: no finding, and every admitted path inside policy.
 */
@Component
class SecurityTask implements TaskHandler {
    static final List<String> DEFAULT_FORBIDDEN = List.of("Runtime\\s*\\.\\s*getRuntime", "ProcessBuilder", "java\\.lang\\.reflect",
            "setAccessible", "sun\\.misc", "javax\\.script", "System\\s*\\.\\s*exit", "java\\.net\\.Socket", "ServerSocket",
            "URLConnection", "java\\.net\\.http", "ClassLoader", "native\\s+[a-zA-Z<]");

    @Override
    public String kind() {
        return "security-scan";
    }

    @Override
    public TaskOutcome run(TaskContext ctx) throws Exception {
        JsonNode admitted = ctx.dep("test").path("admittedFiles");
        List<String> allowed = ctx.scenario().targetPaths();
        List<Pattern> rules = ctx.scenario().forbiddenApis().stream().map(Pattern::compile).toList();
        List<Map<String, Object>> findings = new ArrayList<>();
        for (var it = admitted.fields(); it.hasNext(); ) {
            var e = it.next();
            String why = Policy.refusal(e.getKey(), allowed);
            if (why != null) {
                findings.add(RunStore.map("path", e.getKey(), "rule", "path-policy", "detail", why));
                continue;
            }
            Path file = Path.of(e.getValue().path("file").asText());
            if (!Digests.sha256(file).equals(e.getValue().path("sha256").asText())) {
                return new TaskOutcome.Failed("admitted file " + e.getKey() + " changed after verification");
            }
            String text = Files.readString(file, StandardCharsets.UTF_8);
            for (Pattern rule : rules) {
                if (rule.matcher(text).find()) {
                    findings.add(RunStore.map("path", e.getKey(), "rule", rule.pattern()));
                }
            }
        }
        Map<String, Object> out = RunStore.map("rules", rules.size(), "files", admitted.size(), "findings", findings);
        if (!findings.isEmpty()) {
            return new TaskOutcome.Rejected("security policy: " + findings.size() + " finding(s), first " + findings.get(0), out);
        }
        return new TaskOutcome.Success(out);
    }
}
