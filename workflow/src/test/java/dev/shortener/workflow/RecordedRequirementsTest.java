package dev.shortener.workflow;

import static org.junit.jupiter.api.Assertions.*;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

class RecordedRequirementsTest {
    @TempDir Path tmp;

    @Test
    void recordsExactAnalysisAndCriteriaWithReplayProvenance() throws Exception {
        Path f = tmp.resolve("requirements.json");
        Files.writeString(f, """
                {"answer":"policy-only","normalizedProblem":"Destination policy",
                 "acceptanceCriteria":["AC1 reject private host","AC2 accept public host"]}
                """);
        Map<String, Object> out = new LinkedHashMap<>();
        RecordedRequirements.add(f, "policy-only", out);
        assertEquals(Digests.sha256(f), out.get("analysisSha256"));
        assertEquals("recorded replay (not live generation)", out.get("analysisSource"));
        assertEquals(List.of("AC1 reject private host", "AC2 accept public host"), out.get("acceptance"));
    }

    @Test
    void rejectsWrongAnswerMissingCriteriaDuplicateCriteriaAndInvalidJson() throws Exception {
        Path f = tmp.resolve("requirements.json");
        for (String content : List.of(
                "{\"answer\":\"wrong\",\"acceptanceCriteria\":[\"AC1\"]}",
                "{\"answer\":\"policy-only\"}",
                "{\"answer\":\"policy-only\",\"acceptanceCriteria\":[\"AC1\",\"AC1\"]}",
                "{\"answer\":\"policy-only\",\"acceptanceCriteria\":[null]}",
                "{\"answer\":\"policy-only\",\"answer\":\"policy-only\",\"acceptanceCriteria\":[\"AC1\"]}")) {
            Files.writeString(f, content);
            assertThrows(IOException.class, () -> RecordedRequirements.add(f, "policy-only", new LinkedHashMap<>()));
        }
    }
}
