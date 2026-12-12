package dev.shortener.workflow;

import static org.junit.jupiter.api.Assertions.*;

import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

class SmokeReceiptTest {
    @TempDir Path temp;
    private static final String SCRIPT = "scenarios/contract-lib/smoke.py";
    private static final Path CATALOG = Path.of("../scenarios/contract-lib/smoke-profiles.json");
    private static final String GREEN = "greenfield-shortener-core";
    private static final String BROWN = "brownfield-click-analytics";
    private static final String AMBIG = "ambiguous-safer-links";
    private static final String POLICY = "policy-only";
    private static final String EXPIRY = "policy-and-expiry";

    static ObjectNode receipt(String scenario, String answer) {
        ObjectNode r = RunStore.JSON.createObjectNode();
        r.put("schema", 1).put("state", "passed").put("scenario", scenario).put("answer", answer)
                .put("isolation", "bwrap").put("buildExit", 0).put("jarSha256", "a".repeat(64));
        ObjectNode phases = r.putObject("stages");
        for (String key : List.of("isolation", "build", "moduleTests", "app")) phases.put(key, "passed");
        r.putObject("moduleTests").put("run", 2).put("suites", 1).put("errors", 0)
                .put("failures", 0).put("skipped", 0).put("exit", 0);
        ArrayNode checks = r.putArray("checks");
        for (String id : List.of("smoke.create", "smoke.read", "smoke.redirect")) add(checks, id, 0);
        if (BROWN.equals(scenario)) add(checks, "s2.clicks_counted", 2);
        if (AMBIG.equals(scenario)) {
            add(checks, "s3.redirect_loop[http://sho.rt/abc]", 3);
            add(checks, POLICY.equals(answer) ? "s3.declined_expiry_absent" : "s3.expired_link_410", 3);
        }
        return r;
    }

    private static void add(ArrayNode checks, String id, int stage) {
        checks.addObject().put("id", id).put("stage", stage).put("result", "pass").put("reason", "");
    }

    private String bind(ObjectNode r, String scenario, String answer) throws Exception {
        Path file = temp.resolve("smoke.json");
        RunStore.JSON.writeValue(file.toFile(), r);
        var output = new HashMap<String, Object>();
        String error = SmokeTask.bindReport(file, CATALOG, SCRIPT, scenario, answer, output, false);
        if (error == null) assertEquals(Digests.sha256(file), output.get("smokeSha256"));
        else assertTrue(output.isEmpty());
        return error;
    }

    @Test
    void bindsAllFourCompleteProductReports() throws Exception {
        assertNull(bind(receipt(GREEN, null), GREEN, null));
        assertNull(bind(receipt(BROWN, null), BROWN, null));
        assertNull(bind(receipt(AMBIG, POLICY), AMBIG, POLICY));
        assertNull(bind(receipt(AMBIG, EXPIRY), AMBIG, EXPIRY));
    }

    @Test
    void rejectsPartialDuplicateUnexpectedAndOppositeAnswerChecks() throws Exception {
        var one = receipt(AMBIG, POLICY);
        add(one.putArray("checks"), "smoke.create", 0);
        assertNotNull(bind(one, AMBIG, POLICY));
        var missing = receipt(BROWN, null);
        missing.withArray("checks").remove(3);
        assertNotNull(bind(missing, BROWN, null));
        var duplicate = receipt(AMBIG, POLICY);
        add(duplicate.withArray("checks"), "smoke.create", 0);
        assertNotNull(bind(duplicate, AMBIG, POLICY));
        var wrong = receipt(AMBIG, EXPIRY);
        wrong.put("answer", POLICY);
        assertNotNull(bind(wrong, AMBIG, POLICY));
        var extra = receipt(GREEN, null);
        add(extra.withArray("checks"), "s2.clicks_counted", 2);
        assertNotNull(bind(extra, GREEN, null));
    }

    @Test
    void rejectsWrongTypesStagesAndFailedChecks() throws Exception {
        var wrongAnswer = receipt(GREEN, null);
        wrongAnswer.put("answer", false);
        assertNotNull(bind(wrongAnswer, GREEN, null));
        var wrongType = receipt(GREEN, null);
        ((ObjectNode) wrongType.withArray("checks").get(0)).put("stage", "0");
        assertNotNull(bind(wrongType, GREEN, null));
        var wrongStage = receipt(BROWN, null);
        ((ObjectNode) wrongStage.withArray("checks").get(3)).put("stage", 3);
        assertNotNull(bind(wrongStage, BROWN, null));
        var failed = receipt(GREEN, null);
        ((ObjectNode) failed.withArray("checks").get(0)).put("result", "fail");
        assertNotNull(bind(failed, GREEN, null));
        var skipped = receipt(GREEN, null);
        ((ObjectNode) skipped.get("moduleTests")).put("skipped", 1);
        assertNotNull(bind(skipped, GREEN, null));
        var badSchema = receipt(GREEN, null).put("schema", true);
        assertNotNull(bind(badSchema, GREEN, null));
    }

    @Test
    void rollbackRequiresACompleteFailedProfileWithAnExplicitReason() throws Exception {
        var report = receipt(BROWN, null).put("state", "failed");
        var check = (ObjectNode) report.withArray("checks").get(3);
        check.put("result", "fail").put("reason", "click count differs");
        Path file = temp.resolve("failed.json");
        RunStore.JSON.writeValue(file.toFile(), report);
        assertNull(SmokeTask.bindReport(file, CATALOG, SCRIPT, BROWN, null, new HashMap<>(), true));
        check.put("reason", "");
        RunStore.JSON.writeValue(file.toFile(), report);
        assertNotNull(SmokeTask.bindReport(file, CATALOG, SCRIPT, BROWN, null, new HashMap<>(), true));
    }

    @Test
    void permitsLegacyScriptsWithoutAReportAndRejectsMissingProductReports() {
        Path absent = temp.resolve("smoke.json");
        Map<String, Object> output = new HashMap<>();
        assertNull(SmokeTask.bindReport(absent, CATALOG, "custom.py", "fixture", null, output, false));
        assertNotNull(SmokeTask.bindReport(absent, CATALOG, SCRIPT, GREEN, null, output, false));
        assertTrue(output.isEmpty());
    }
}
