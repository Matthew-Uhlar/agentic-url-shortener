package dev.shortener.workflow;

import static dev.shortener.workflow.ApprovalGate.Decision.APPROVE;
import static dev.shortener.workflow.ApprovalGate.Role.OWNER;
import static dev.shortener.workflow.ApprovalGate.Role.TECHNICAL;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.stream.Collectors;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * A local integration experiment. Only the signed-in custom-code predicate fits
 * the pinned one-file contract. Authorization, UI and persistence are out of scope.
 * The generator and failure injection are test-only. No provider is instantiated
 * by the generator, no model is contacted and all role decisions are simulated.
 */
@SpringBootTest
@EnabledIfEnvironmentVariable(named = "WORKFLOW_DB_URL", matches = ".+")
@EnabledIfEnvironmentVariable(named = "WORKFLOW_REAL_VERIFIER_ROOT", matches = ".+")
class OfflinePlannerGraphTest {
    private static final String REQUEST = "Allow signed-in users to choose custom short codes.";
    private static final String TARGET = "src/main/java/demo/ShortCode.java";
    private static final String IMPL = "impl-main";

    @Autowired JdbcTemplate jdbc;
    @Autowired TransactionTemplate tx;
    @TempDir Path tmp;

    // Sample the actual supported template, never evaluate arbitrary Python from a proposal.
    // The independent runner, not this sampler, decides whether the generated Java is correct.
    private static final String SAMPLE = """
            import json, sys
            sys.path.insert(0, sys.argv[1])
            import features, offline_features
            program = offline_features.preview(sys.argv[2])["program"]
            checks = features.run_tests(program, 60, 1024)
            if not checks or not all(item["passed"] for item in checks):
                sys.exit(1)
            def accepts(value):
                result = features.evaluate(program, "https://example.org/", value, True, 60, 1024)
                return result["allow"] and result["code"] == value
            width, = [n for n in range(1, 33) if accepts("A" * n)]
            alphabet = "".join(chr(n) for n in range(32, 127) if accepts(chr(n) * width))
            print(json.dumps(dict(width=width, alphabet=alphabet, program=program,
                                   plannerChecks=len(checks)), sort_keys=True, separators=(",", ":")))
            """;

    private JsonNode sample() throws Exception {
        var result = Processes.run(List.of("/usr/bin/python3", "-I", "-B", "-c", SAMPLE,
                World.REPO.resolve("tools/engineering-workspace").toString(), REQUEST),
                tmp, Map.of("PATH", "/usr/bin:/bin"), null, Duration.ofSeconds(10), null, null);
        assertFalse(result.timedOut());
        assertEquals(0, result.exit(), "the current offline planner must support the custom-code template");
        JsonNode shape = Contracts.readEvidence(result.stdout());
        assertEquals(8, shape.path("width").asInt());
        assertEquals("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz", shape.path("alphabet").textValue());
        return shape;
    }

    private enum Generation { LOOKUP, MASKS, WRONG_LENGTH }

    private record Proposal(Path file, String sourceSha, String patchSha) {}

    private Proposal generate(JsonNode shape, Generation mode) throws Exception {
        String alphabet = shape.get("alphabet").asText();
        int width = shape.get("width").asInt();
        String rejection = "\"%s\".indexOf(c) < 0".formatted(alphabet);
        if (mode == Generation.MASKS) {
            long[] masks = new long[2];
            alphabet.chars().forEach(c -> masks[c / 64] |= 1L << (c % 64));
            rejection = "c >= 128 || ((c < 64 ? 0x%xL : 0x%xL) & (1L << (c %% 64))) == 0"
                    .formatted(masks[0], masks[1]);
        }
        if (mode == Generation.WRONG_LENGTH) width++;
        String source = """
                package demo;

                public final class ShortCode {
                    private ShortCode() {}
                    public static boolean isValid(String input) {
                        if (input == null || input.length() != %d) return false;
                        for (int pos = input.length() - 1; pos >= 0; --pos) {
                            char c = input.charAt(pos);
                            if (%s) return false;
                        }
                        return true;
                    }
                }
                """.formatted(width, rejection);
        String patch = """
                diff --git a/%s b/%s
                new file mode 100644
                --- /dev/null
                +++ b/%s
                @@ -0,0 +1,%d @@
                """.formatted(TARGET, TARGET, TARGET, source.lines().count())
                + source.lines().map(line -> "+" + line + "\n").collect(Collectors.joining());
        try (var recorded = Files.list(World.CORRECT.getParent())) {
            for (Path fixture : recorded.filter(p -> p.toString().endsWith(".json")).toList()) {
                assertNotEquals(Contracts.readEvidence(Files.readAllBytes(fixture)).path("candidateDiff").asText(), patch);
            }
        }
        Path file = tmp.resolve(mode + ".json");
        Files.writeString(file, RunStore.json(Map.of(
                "fixture", "greenfield-short-code-v1", "model", "none",
                "provenance", "Generated during OfflinePlannerGraphTest from the custom-code rule using " + mode,
                "requirementSha256", Digests.sha256(World.REQUIREMENT),
                "plannerSha256", RunStore.sha(RunStore.json(shape)), "candidateDiff", patch)));
        return new Proposal(file, RunStore.sha(source), RunStore.sha(patch));
    }

    private List<String> attempts(UUID id, String key) {
        return jdbc.queryForList("""
                select plan_revision || '/' || handler || '/' || status
                from task_attempt where run_id=? and key=? order by attempt
                """, String.class, id, key);
    }

    private Map<String, Object> trace(World w, UUID id) {
        return RunStore.map("run", id, "state", w.run(id).state(), "promotions", w.promotions(id),
                "tasks", w.store.tasks(id).stream().map(t -> RunStore.map("key", t.key(), "dependsOn", t.dependsOn(),
                        "stage", t.stage(), "status", t.status(), "planRevision", t.planRevision())).toList(),
                "decisions", jdbc.queryForList("select role, decision, plan_revision, provenance from approval "
                        + "where run_id = ? order by id", id),
                "attempts", w.attempts(id), "events", w.store.events(id).stream()
                        .map(e -> e.get("kind")).toList());
    }

    private Map<String, Object> verified(World w, UUID id, Proposal expected) throws Exception {
        JsonNode test = w.store.output(id, "test");
        assertEquals("verified", test.path("verdict").asText());
        assertEquals(1072, test.path("caseCount").asInt());
        assertEquals(expected.sourceSha(), w.binding(id).candidateSha256());
        assertEquals(expected.patchSha(), w.binding(id).patchSha256());
        assertEquals(Digests.sha256(expected.file()), w.store.output(id, "integrate").path("proposalSha256").asText());
        Path receipt = Path.of(test.path("receiptPath").asText());
        assertEquals(Digests.sha256(receipt), test.path("evidenceSha256").asText());
        JsonNode receiptData = Contracts.readEvidence(Files.readAllBytes(receipt));
        return RunStore.map("binding", w.binding(id), "proposalSha256", Digests.sha256(expected.file()),
                "candidateDiff", Contracts.readEvidence(Files.readAllBytes(expected.file())).get("candidateDiff"),
                "receiptSha256", Digests.sha256(receipt), "cases", test.get("caseCount"),
                "stages", test.get("stages"), "trustedFilesSha256", receiptData.get("trustedFilesSha256"),
                "challengeSha256", receiptData.get("challengeSha256"), "replySha256", receiptData.get("replySha256"));
    }

    @Test
    @Timeout(180)
    void generatedRuleReplansAfterStopAndRejectsStaleApproval() throws Exception {
        JsonNode shape = sample();
        assertEquals(shape, sample());
        Proposal lookup = generate(shape, Generation.LOOKUP);
        Proposal masks = generate(shape, Generation.MASKS);
        Proposal mutant = generate(shape, Generation.WRONG_LENGTH);
        World w = new World(jdbc, tx, tmp, 2);
        Path trusted = Path.of(System.getenv("WORKFLOW_REAL_VERIFIER_ROOT")).toRealPath();
        assertNotEquals(w.verifierRoot.toRealPath(), trusted);
        WorkflowSettings real = new WorkflowSettings(w.home, trusted, Set.of("codex"), Set.of("owner"),
                Duration.ofSeconds(15), Duration.ofSeconds(45), 2, true, 2, 24, Duration.ofMinutes(2), "/usr/bin:/bin");
        ApprovalGate gate = new ApprovalGate(jdbc, tx, w.store, real);
        RunControl control = new RunControl(jdbc, tx, w.store, real, gate);

        UUID outage = w.submit(lookup.file(), "local-planner");
        UUID wrong = w.submit(mutant.file(), "local-planner");
        String requirement = Files.readString(World.REQUIREMENT);
        JsonNode spec = RunStore.JSON.readTree(Scenario.legacy(requirement, lookup.file(), "local-planner").json());
        // Exercise the existing fallback edge. The primary slot is exclusively a fault injector.
        ((ObjectNode) spec.get("proposal")).put("live", true);
        UUID id = w.store.create(Scenario.fromJson(spec.toString(), null), requirement, "test");

        var handlers = new ArrayList<>(w.handlers(real, gate));
        handlers.removeIf(h -> h.kind().equals("live-proposal") || h.kind().equals("verify"));
        handlers.add(new TaskHandler() {
            public String kind() { return "live-proposal"; }
            public TaskOutcome run(TaskContext ctx) {
                return ctx.run().planRevision() == 1
                        ? new TaskOutcome.Blocked("simulated proposal worker outage")
                        : new TaskOutcome.Unavailable("simulated missing proposal worker");
            }
        });
        handlers.add(new TaskHandler() {
            private final VerifyTask verifier = new VerifyTask(real, w.store);
            public String kind() { return verifier.kind(); }
            public TaskOutcome run(TaskContext ctx) throws Exception {
                if (ctx.run().id().equals(outage)) return new TaskOutcome.Blocked("simulated verifier outage");
                if (ctx.run().id().equals(id) && ctx.run().planRevision() == 1 && ctx.attempt() == 1) {
                    return new TaskOutcome.Blocked("simulated transient verifier outage");
                }
                TaskOutcome outcome = verifier.run(ctx);
                if (ctx.run().id().equals(id) && ctx.run().planRevision() == 1 && outcome instanceof TaskOutcome.Success) {
                    // Request a stop while the real verifier task is still in flight.
                    if (!control.stop(id, "owner", "simulated maintenance").accepted()) {
                        return new TaskOutcome.Failed("stop was refused");
                    }
                }
                return outcome;
            }
        });
        WorkflowEngine engine = new WorkflowEngine(w.store, real, handlers);

        assertEquals(State.FAILED, engine.drive(outage));
        assertEquals(List.of("1/verify/BLOCKED", "1/verify/BLOCKED"), attempts(outage, "test"));
        assertEquals(1, w.events(outage, "TASK_RETRY"));
        assertEquals(0, w.events(outage, "TASK_FALLBACK"));
        assertEquals(0, w.events(outage, "VERIFIER_INVOKED"));
        assertEquals(State.FAILED, engine.drive(outage));
        assertEquals(2, w.attemptsOf(outage, "test"));

        assertEquals(State.REJECTED, engine.drive(wrong), () -> w.run(wrong).failureReason());
        assertTrue(w.run(wrong).failureReason().contains("incorrect result at case "));
        assertEquals(List.of("1/verify/REJECTED"), attempts(wrong, "test"));
        assertEquals(0, w.events(wrong, "TASK_RETRY"));
        for (UUID failed : List.of(outage, wrong)) {
            assertEquals(0, w.attemptsOf(failed, "release"));
            assertEquals(0, w.promotions(failed));
            assertTrue(w.store.approvals(failed).isEmpty());
            assertEquals(w.store.output(failed, "baseline").path("baseCommit").asText(), w.targetMain());
        }

        assertEquals(State.STOPPED, engine.drive(id), () -> w.run(id).failureReason());
        assertEquals(List.of("1/live-proposal/BLOCKED", "1/live-proposal/BLOCKED",
                "1/replay-proposal/SUCCEEDED"), attempts(id, IMPL));
        assertEquals(2, w.events(id, "TASK_RETRY"));
        assertEquals(1, w.events(id, "TASK_FALLBACK"));
        assertEquals(List.of("1/verify/BLOCKED", "1/verify/SUCCEEDED"), attempts(id, "test"));
        assertEquals(1, w.events(id, "STOPPED"));
        assertEquals(State.STOPPED, engine.drive(id));
        for (String downstream : List.of("security", "docs", "release", "promote")) {
            assertEquals(0, w.attemptsOf(id, downstream));
        }
        assertTrue(control.resume(id, "owner", "simulated outage resolved").accepted());
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, engine.drive(id), () -> w.run(id).failureReason());
        assertEquals(1, w.events(id, "VERIFIER_INVOKED"));
        var first = verified(w, id, lookup);
        ApprovalGate.Binding stale = w.binding(id);
        assertTrue(gate.decide(id, TECHNICAL, "codex", APPROVE, stale).accepted());
        assertTrue(control.replan(id, "owner", IMPL, masks.file(), "Replace linear lookup with two ASCII masks").accepted());
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, engine.drive(id), () -> w.run(id).failureReason());
        var second = verified(w, id, masks);
        ApprovalGate.Binding current = w.binding(id);
        assertEquals(2, current.planRevision());
        assertEquals(stale.requirementSha256(), current.requirementSha256());
        assertNotEquals(stale.candidateSha256(), current.candidateSha256());
        assertNotEquals(stale.patchSha256(), current.patchSha256());
        assertNotEquals(stale.evidenceSha256(), current.evidenceSha256());
        assertEquals(2, w.events(id, "VERIFIER_INVOKED"));
        assertEquals(2, w.events(id, "TASK_FALLBACK"));
        assertEquals(2, w.events(id, "TASK_RETRY"));
        assertEquals(List.of("1/live-proposal/BLOCKED", "1/live-proposal/BLOCKED", "1/replay-proposal/SUCCEEDED",
                "2/live-proposal/UNAVAILABLE", "2/replay-proposal/SUCCEEDED"), attempts(id, IMPL));
        assertEquals(List.of("1/verify/BLOCKED", "1/verify/SUCCEEDED", "2/verify/SUCCEEDED"), attempts(id, "test"));
        assertEquals(w.run(id).baseCommit(), w.targetMain());
        var refused = gate.decide(id, TECHNICAL, "codex", APPROVE, stale);
        assertFalse(refused.accepted());
        assertTrue(refused.reason().contains("stale: plan revision differs"));
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.run(id).state());
        assertEquals(0, w.promotions(id));
        assertTrue(gate.decide(id, TECHNICAL, "codex", APPROVE, current).accepted());
        var ownerRefusal = gate.decide(id, OWNER, "owner", APPROVE, stale);
        assertFalse(ownerRefusal.accepted());
        assertTrue(ownerRefusal.reason().contains("stale: plan revision differs"));
        assertEquals(2, w.events(id, "APPROVAL_REFUSED"));
        assertTrue(gate.decide(id, OWNER, "owner", APPROVE, current).accepted());
        assertEquals(State.PROMOTED, engine.drive(id, current));
        assertEquals(State.PROMOTED, engine.drive(id));
        assertEquals(1, w.promotions(id));
        assertEquals(current.candidateCommit(), w.targetMain());
        assertEquals(masks.sourceSha(), Digests.sha256(Git.blob(w.target(), "refs/heads/main:" + TARGET)));
        // A new revision must rebind the target before it can publish a candidate.
        assertEquals(List.of("1/baseline/SUCCEEDED", "2/baseline/SUCCEEDED"), attempts(id, "baseline"));
        w.assertEachTaskOnce(id, "requirements", "design", "plan", "promote", "smoke");
        assertEquals(0, w.verifierInvocations(), "the World helper's fake verifier must never run");

        var proof = RunStore.map("scope", "Test-only signed-in custom-code syntax, unchanged pinned requirement. "
                        + "Simulated role decisions, disposable Git target and injected faults. No provider calls.",
                "database", jdbc.queryForObject("show server_version", String.class), "java", Runtime.version().feature(),
                "request", REQUEST, "planner", shape, "plannerSha256", RunStore.sha(RunStore.json(shape)),
                "plannerSourceSha256", Digests.sha256(World.REPO.resolve("tools/engineering-workspace/offline_features.py")),
                "evaluatorSourceSha256", Digests.sha256(World.REPO.resolve("tools/engineering-workspace/features.py")),
                "testSourceSha256", Digests.sha256(Path.of("src/test/java/dev/shortener/workflow/OfflinePlannerGraphTest.java")),
                "lookup", first, "masks", second, "staleRefusal", refused.reason(), "staleOwnerRefusal", ownerRefusal.reason(),
                "promotedRevision", current.planRevision(), "promotedCommit", w.targetMain(),
                "wrongLengthCandidateSha256", mutant.sourceSha(), "wrongLengthPatchSha256", mutant.patchSha(),
                "replanned", trace(w, id), "verifierOutage", trace(w, outage), "wrongLength", trace(w, wrong));
        Path report = Path.of("target/offline-planner-graph.json");
        Files.createDirectories(report.getParent());
        Files.writeString(report, RunStore.JSON.writerWithDefaultPrettyPrinter().writeValueAsString(proof) + "\n");
    }
}
