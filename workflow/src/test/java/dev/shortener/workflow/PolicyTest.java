package dev.shortener.workflow;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.List;
import org.junit.jupiter.api.Test;

/** Directory patterns in target paths (scenario format used by the three scenarios). */
class PolicyTest {
    static final List<String> SCENARIO = List.of("shortener/pom.xml", "shortener/src/**", "docs/shortener/README.md");

    @Test
    void patternsCoverFilesBelowThemOnly() {
        assertNull(Policy.refusal("shortener/src/main/java/A.java", SCENARIO));
        assertNull(Policy.refusal("docs/shortener/README.md", SCENARIO));
        assertNotNull(Policy.refusal("shortener/srcX/A.java", SCENARIO));
        assertNotNull(Policy.refusal("shortener/README.md", SCENARIO));
    }

    @Test
    void buildFilesNeedAnExactEntryEvenUnderAPattern() {
        assertNull(Policy.refusal("shortener/pom.xml", SCENARIO));
        assertNotNull(Policy.refusal("shortener/src/pom.xml", SCENARIO));
    }

    @Test
    void trustBaseAndProjectDocsStayOutOfReach() {
        List<String> greedy = List.of("docs/**", "scenarios/**", "workflow/src/**");
        for (String p : greedy) {
            assertNotNull(Policy.patternRefusal(p, greedy), p);
        }
        assertNotNull(Policy.refusal("docs/LIVING-HANDOFF.md", List.of("docs/LIVING-HANDOFF.md")));
        assertNotNull(Policy.refusal("docs/evidence/x.json", List.of("docs/evidence/x.json")));
        assertNotNull(Policy.refusal("shortener/src/.hidden", SCENARIO));
        assertNotNull(Policy.refusal("shortener/src/../../tools/x", SCENARIO));
        assertNotNull(Policy.patternRefusal("shortener/**", SCENARIO), "pattern wider than the scenario's");
        assertNull(Policy.patternRefusal("shortener/src/main/**", SCENARIO));
    }

    @Test
    void overlappingEntriesAreDetected() {
        assertTrue(Policy.overlaps("shortener/src/**", "shortener/src/main/A.java"));
        assertTrue(Policy.overlaps("shortener/src/main/**", "shortener/src/**"));
        assertFalse(Policy.overlaps("shortener/src/main/code/**", "shortener/src/main/link/**"));
        assertFalse(Policy.overlaps("shortener/src/main/resources/**", "shortener/src/main/java/App.java"));
    }
}
