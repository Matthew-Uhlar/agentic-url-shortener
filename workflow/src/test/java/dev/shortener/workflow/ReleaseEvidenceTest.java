package dev.shortener.workflow;

import com.fasterxml.jackson.databind.node.ObjectNode;
import java.nio.file.Files;
import java.nio.file.Path;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;

class ReleaseEvidenceTest {
    @TempDir Path tmp;

    private ObjectNode manifest() throws Exception {
        Path note = Files.writeString(tmp.resolve("note.md"), "reviewed");
        ObjectNode manifest = RunStore.JSON.createObjectNode();
        manifest.putObject("changeNote").put("path", note.toString()).put("sha256", Digests.sha256(note));
        return manifest;
    }

    @Test
    void existingProductManifestMustMatchTheVerifiedAnswerAndItsCurrentRequirement() throws Exception {
        Scenario scenario = Scenario.fromJson("""
                {"proposal":{"replayByAnswer":{"policy-only":"chosen"}}}
                """, tmp);
        Path revised = Files.createDirectories(tmp.resolve("chosen")).resolve("requirements.json");
        Files.writeString(revised, "verified requirement");
        String digest = Digests.sha256(revised);
        ObjectNode receipt = RunStore.JSON.createObjectNode().put("schema", 2).put("answer", "policy-only")
                .put("revisedRequirementSha256", digest);
        ObjectNode manifest = manifest().put("answer", "policy-only").put("revisedRequirementSha256", digest);
        assertNull(ReleaseEvidence.supportingProblem(manifest, receipt, scenario, "policy-only"));
        assertNotNull(ReleaseEvidence.supportingProblem(manifest, receipt, scenario, "policy-and-expiry"));

        Files.writeString(revised, "new requirement");
        assertNotNull(ReleaseEvidence.supportingProblem(manifest, receipt, scenario, "policy-only"));
        manifest.put("revisedRequirementSha256", Digests.sha256(revised));
        assertNotNull(ReleaseEvidence.supportingProblem(manifest, receipt, scenario, "policy-only"));
        Files.delete(revised);
        manifest.put("revisedRequirementSha256", digest);
        assertNotNull(ReleaseEvidence.supportingProblem(manifest, receipt, scenario, "policy-only"));
        manifest.put("revisedRequirementSha256", "");
        assertNotNull(ReleaseEvidence.supportingProblem(manifest, receipt, scenario, "policy-only"));
    }

    @Test
    void brownfieldImpactReportMustExistAndMatchItsBoundDigest() throws Exception {
        ObjectNode manifest = manifest();
        ObjectNode receipt = RunStore.JSON.createObjectNode().put("schema", 2);
        Path impact = Files.writeString(tmp.resolve("impact.json"), "{}");
        manifest.putObject("lineage").put("impact-check", "output-digest");
        assertNotNull(ReleaseEvidence.supportingProblem(manifest, receipt, null, null));
        manifest.putObject("impactCheck").put("path", impact.toString()).put("sha256", Digests.sha256(impact));
        assertNull(ReleaseEvidence.supportingProblem(manifest, receipt, null, null));
        Files.writeString(impact, "replacement");
        assertNotNull(ReleaseEvidence.supportingProblem(manifest, receipt, null, null));
        Files.delete(impact);
        assertNotNull(ReleaseEvidence.supportingProblem(manifest, receipt, null, null));
    }

    @Test
    void legacyRunnerAllowsItsHistoricalEmptyRequirementBindingOnly() throws Exception {
        ObjectNode manifest = manifest().put("answer", "eight").put("revisedRequirementSha256", "");
        ObjectNode receipt = RunStore.JSON.createObjectNode().put("schema", 1);
        assertNull(ReleaseEvidence.supportingProblem(manifest, receipt, null, "eight"));
        manifest.remove("revisedRequirementSha256");
        assertNull(ReleaseEvidence.supportingProblem(manifest, receipt, null, "eight"));
        manifest.put("revisedRequirementSha256", "a".repeat(64));
        assertNotNull(ReleaseEvidence.supportingProblem(manifest, receipt, null, "eight"));
    }
}
