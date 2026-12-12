package dev.shortener.workflow;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assertions.assertThrows;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.function.Consumer;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;

/**
 * The pinned receipt contracts (Codex re-review of c1f5ff2, blocker 2). The four committed
 * observed product receipts are the positive vectors; each negative case changes one thing a weak check let
 * through. The baseline manifest computed from a Git commit must equal the verifier's.
 */
class ContractsTest {
    static final Path REPO = Path.of("..").toAbsolutePath().normalize();

    @TempDir Path tmp;

    record Vector(Scenario scenario, String verifier, String answer, JsonNode receipt, Path folder) {
    }

    Vector vector(String evidence, String scenarioId, String answer) throws Exception {
        Path dir = REPO.resolve("docs/evidence/scenarios-observed").resolve(evidence);
        Scenario s = Scenario.load(REPO.resolve("scenarios").resolve(scenarioId));
        JsonNode r = RunStore.JSON.readTree(Files.readAllBytes(dir.resolve("receipt.json")));
        String verifier = "scenarios/" + scenarioId + "/contract/" + r.path("verifier").asText();
        return new Vector(s, verifier, answer, r, dir);
    }

    Contracts.Expect expect(Vector v, String manifest) throws Exception {
        String requirement = Digests.sha256(v.scenario().requirementText().getBytes(java.nio.charset.StandardCharsets.UTF_8));
        return new Contracts.Expect(v.scenario(), v.verifier(), v.answer(), requirement, "unused", manifest, REPO);
    }

    /** A Git repository holding exactly the scenario's baseline directory. */
    String manifestFromGit(Scenario s, Consumer<Path> change) throws Exception {
        Path repo = tmp.resolve("repo-" + s.id() + System.nanoTime());
        Path src = s.baselineDir();
        Files.createDirectories(repo);
        try (var files = Files.walk(src)) {
            for (Path p : files.toList()) {
                Path to = repo.resolve(src.relativize(p).toString());
                if (Files.isDirectory(p)) {
                    Files.createDirectories(to);
                } else {
                    Files.copy(p, to, java.nio.file.StandardCopyOption.COPY_ATTRIBUTES);
                }
            }
        }
        change.accept(repo);
        Git.must(repo, "init", "-q", "-b", "main");
        Git.must(repo, "add", "-A");
        Git.must(repo, Git.identity("t", "t@example.invalid", "2026-01-01T00:00:00Z"), "commit", "-q", "--allow-empty", "-m", "base");
        return Git.manifestDigest(repo, Git.must(repo, "rev-parse", "HEAD"));
    }

    @ParameterizedTest
    @CsvSource(nullValues = "-", value = {
            "greenfield, greenfield-shortener-core, -",
            "brownfield, brownfield-click-analytics, -",
            "ambiguous-policy-and-expiry, ambiguous-safer-links, policy-and-expiry",
            "ambiguous-policy-only, ambiguous-safer-links, policy-only"})
    void committedRunsMeetTheirContractAndTheGitManifestMatchesTheVerifiers(String evidence, String id, String answer) throws Exception {
        Vector v = vector(evidence, id, answer);
        String manifest = manifestFromGit(v.scenario(), p -> { });
        assertEquals(v.receipt().path("baselineManifestSha256").asText(), manifest, "Java and Python compute the same baseline manifest");
        Contracts.Expect current = expect(v, manifest);
        assertNull(Contracts.verifiedProblem(v.receipt(), v.folder(), current));
        Path historical = REPO.resolve("docs/evidence/orchestration").resolve(evidence);
        var old = RunStore.JSON.readTree(Files.readAllBytes(historical.resolve("receipt.json")));
        assertNotNull(Contracts.verifiedProblem(old, historical, current),
                "the historical engine run did not exercise the current collision contract");
    }

    @Test
    void legacyRunnerPinsTheEmptyTreeAndExactlyItsTrustedInputs() throws Exception {
        Scenario s = Scenario.legacy("legacy fixture", REPO.resolve("fixture.json"), "worker");
        var receipt = RunStore.JSON.createObjectNode().put("schema", 1).put("caseCount", 1072);
        receipt.putObject("stages").put("admission", "passed").put("compile", "passed").put("contract", "passed");
        var trusted = receipt.putObject("trustedFilesSha256");
        for (String path : List.of("runner/verify-candidate", "runner/admit_candidate.py", "runner/Probe.java",
                "runner/candidate_oracle.py", "runner/isolation/launcher.py", "runner/isolation/Compile.java",
                "runner/isolation/Additional.java")) {
            Path file = tmp.resolve(path);
            Files.createDirectories(file.getParent());
            Files.writeString(file, path);
            trusted.put(path, Digests.sha256(file));
        }
        // Source archives have no checkout history. Use the fixtures above as the negative control.
        Git.must(tmp, "init", "-q");
        Git.must(tmp, "add", "--", "runner");
        String nonempty = Git.must(tmp, "write-tree");
        assertTrue(!Git.EMPTY_TREE.equals(nonempty));
        for (String plan : List.of(Git.EMPTY_TREE, nonempty)) {
            var expected = new Contracts.Expect(s, Contracts.RUNNER, null, "", plan, "", tmp);
            for (String claimed : List.of(Git.EMPTY_TREE, nonempty)) {
                receipt.put("baselineGitTree", claimed);
                String problem = Contracts.verifiedProblem(receipt, tmp, expected);
                if (Git.EMPTY_TREE.equals(plan) && Git.EMPTY_TREE.equals(claimed)) assertNull(problem);
                else assertNotNull(problem, "plan " + plan + " and receipt " + claimed);
            }
        }
        receipt.put("baselineGitTree", Git.EMPTY_TREE);
        var empty = new Contracts.Expect(s, Contracts.RUNNER, null, "", Git.EMPTY_TREE, "", tmp);
        String oracle = "runner/candidate_oracle.py";
        JsonNode correct = trusted.remove(oracle);
        assertNotNull(Contracts.verifiedProblem(receipt, tmp, empty), "missing trusted helper");
        trusted.put("runner/unused.py", correct.textValue());
        assertNotNull(Contracts.verifiedProblem(receipt, tmp, empty), "replacing a required helper");
        trusted.set(oracle, correct);
        assertNotNull(Contracts.verifiedProblem(receipt, tmp, empty), "extra unrecognized file");
        trusted.remove("runner/unused.py");
        trusted.put(oracle, "0".repeat(64));
        assertNotNull(Contracts.verifiedProblem(receipt, tmp, empty), "changed helper digest");
        trusted.set(oracle, correct);
        Files.delete(tmp.resolve(oracle));
        assertNotNull(Contracts.verifiedProblem(receipt, tmp, empty), "helper absent from the trusted root");
    }

    String problem(Consumer<ObjectNode> edit) throws Exception {
        Vector v = vector("brownfield", "brownfield-click-analytics", null);
        ObjectNode r = v.receipt().deepCopy();
        edit.accept(r);
        return Contracts.verifiedProblem(r, v.folder(), expect(v, v.receipt().path("baselineManifestSha256").asText()));
    }

    @Test
    void weakOrMismatchedReceiptsAreRefused() throws Exception {
        assertNotNull(problem(r -> r.remove("isolation")), "isolation may not be absent");
        assertNotNull(problem(r -> r.put("isolation", "none")));
        assertNotNull(problem(r -> {
            ObjectNode st = r.putObject("stages");
            st.put("admission", "passed");
            st.put("contract", "passed");
        }), "two stages are not the contract");
        assertNotNull(problem(r -> ((ObjectNode) r.path("stages")).put("baselineBuild", "skipped")), "only greenfield skips the baseline build");
        assertNotNull(problem(r -> r.put("schema", 1)));
        assertNotNull(problem(r -> r.put("caseCount", 1).put("passedCount", 1)), "one passing case is not the contract");
        assertNotNull(problem(r -> r.put("checksSha256", "0".repeat(64))));
        assertNotNull(problem(r -> r.put("answer", "policy-only")), "an answer the run did not select");
        assertNotNull(problem(r -> r.remove("answer")));
        assertNotNull(problem(r -> r.put("answer", 0)));
        assertNotNull(problem(r -> r.remove("revisedRequirementSha256")));
        assertNotNull(problem(r -> r.put("revisedRequirementSha256", false)));
        assertNotNull(problem(r -> r.put("verifier", "verify-policy-only")));
        assertNotNull(problem(r -> r.put("scenarioKind", "greenfield")));
        assertNotNull(problem(r -> ((ObjectNode) r.path("trustedFilesSha256")).put("scenarios/contract-lib/harness.py", "0".repeat(64))),
                "a verifier file that differs from the trust base");
        assertNotNull(problem(r -> ((ObjectNode) r.path("trustedFilesSha256")).remove("scenarios/contract-lib/sandbox.py")),
                "every library file must be listed");
        assertNotNull(problem(r -> ((ArrayNode) r.withArray("failedChecks")).add("x")));
        assertNotNull(problem(r -> r.remove("failedChecks")));
        assertNotNull(problem(r -> r.put("passedCount", r.path("caseCount").intValue() + 0.5)));
        assertNotNull(problem(r -> r.put("buildExit", 1)));
        assertNotNull(problem(r -> ((ObjectNode) r.path("moduleTests")).put("failures", 1)));
        assertNotNull(problem(r -> ((ObjectNode) r.path("moduleTests")).put("suites", 0)));
        assertNotNull(problem(r -> {
            ObjectNode reviewer = (ObjectNode) r.path("reviewerTests").path("files");
            String source = reviewer.fieldNames().next();
            reviewer.remove(source);
            ((ObjectNode) r.path("trustedFilesSha256")).remove(source);
        }), "the verifier root determines which reviewer sources must be present");
    }

    @Test
    void greenfieldRequiresSkippedBaselineAndDirectCheckEvidence() throws Exception {
        Vector v = vector("greenfield", "greenfield-shortener-core", null);
        Contracts.Expect expected = expect(v, v.receipt().path("baselineManifestSha256").textValue());
        ObjectNode changed = v.receipt().deepCopy();
        ((ObjectNode) changed.path("stages")).put("baselineBuild", "passed");
        assertNotNull(Contracts.verifiedProblem(changed, v.folder(), expected));
        Files.createSymbolicLink(tmp.resolve("checks.json"), v.folder().resolve("checks.json"));
        assertNotNull(Contracts.verifiedProblem(v.receipt(), tmp, expected));
    }

    @Test
    void checkRowsMustMatchTheirStageAndReasonEvenWhenTheDigestMatches() throws Exception {
        Vector v = vector("brownfield", "brownfield-click-analytics", null);
        Contracts.Expect expected = expect(v, v.receipt().path("baselineManifestSha256").textValue());
        for (String field : List.of("stage", "reason")) {
            ObjectNode report = (ObjectNode) Contracts.readEvidence(Files.readAllBytes(v.folder().resolve("checks.json")));
            ObjectNode first = (ObjectNode) report.path("checks").get(0);
            if (field.equals("stage")) first.put("stage", 99);
            else first.put("reason", "inconclusive");
            byte[] bytes = RunStore.JSON.writeValueAsBytes(report);
            Files.write(tmp.resolve("checks.json"), bytes);
            ObjectNode receipt = v.receipt().deepCopy();
            receipt.put("checksSha256", Digests.sha256(bytes));
            String problem = Contracts.verifiedProblem(receipt, tmp, expected);
            assertNotNull(problem, field);
            assertTrue(problem.contains("stage, result or reason"), problem);
        }
    }

    @Test
    void evidenceReaderRequiresOneUnambiguousObject() {
        for (String value : List.of("", "null", "[]", "{} {}", "{\"checks\":[{\"stage\":1,\"stage\":2}]}")) {
            assertThrows(java.io.IOException.class,
                    () -> Contracts.readEvidence(value.getBytes(java.nio.charset.StandardCharsets.UTF_8)), value);
        }
    }

    @Test
    void anExtraUntouchedBaseFileIsNotTheBaselineTheVerifierBuilt() throws Exception {
        Vector v = vector("brownfield", "brownfield-click-analytics", null);
        String withExtra = manifestFromGit(v.scenario(), repo -> {
            try {
                Files.writeString(repo.resolve("EXTRA.txt"), "not in the verified baseline\n");
            } catch (java.io.IOException e) {
                throw new java.io.UncheckedIOException(e);
            }
        });
        String why = Contracts.verifiedProblem(v.receipt(), v.folder(), expect(v, withExtra));
        assertNotNull(why);
        assertTrue(why.contains("baseline manifest"), why);
    }

    @Test
    void onlyPinnedEntryPointsHaveAContract() {
        assertEquals(Contracts.Profile.RUNNER_V1, Contracts.profile("runner/verify-candidate", "x"));
        assertEquals(Contracts.Profile.CONTRACT_LIB_V2, Contracts.profile("scenarios/x/contract/verify-policy-only", "x"));
        assertNull(Contracts.profile("scenarios/y/contract/verify", "x"), "another scenario's verifier");
        assertNull(Contracts.profile("scenarios/contract-lib/harness.py", "contract-lib"));
        assertNull(Contracts.profile("scenarios/x/contract/../../../tools/evil", "x"));
        assertNull(Contracts.profile("tools/run-scenario.sh", "x"));
        assertEquals(Map.of(), Map.of());
    }

    @Test
    void theEngineRequiresExactlyTheLibraryEveryVerifierSnapshots() throws Exception {
        var tuple = java.util.regex.Pattern.compile("LIB_FILES = \\(([^)]*)\\)", java.util.regex.Pattern.DOTALL);
        try (var verifiers = java.nio.file.Files.find(REPO.resolve("scenarios"), 3,
                (p, a) -> p.getParent().getFileName().toString().equals("contract") && p.getFileName().toString().startsWith("verify"))) {
            List<Path> all = verifiers.toList();
            assertTrue(all.size() >= 4, "found " + all);
            for (Path v : all) {
                var m = tuple.matcher(java.nio.file.Files.readString(v));
                assertTrue(m.find(), v.toString());
                List<String> names = java.util.Arrays.stream(m.group(1).split(","))
                        .map(t -> t.strip().replace("\"", "")).filter(t -> !t.isEmpty()).toList();
                String scenario = v.getParent().getParent().getFileName().toString();
                var expected = new java.util.ArrayList<>(Contracts.LIB_FILES);
                if (scenario.equals("protected-links")) expected.add("source_checks.py");
                if (scenario.equals("labeled-links")) expected.add("label_checks.py");
                assertEquals(expected, names, v.toString());
                assertEquals(names, Contracts.verifierModules(scenario), v.toString());
            }
        }
    }
}
