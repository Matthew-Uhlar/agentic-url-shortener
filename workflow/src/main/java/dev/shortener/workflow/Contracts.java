package dev.shortener.workflow;

import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectReader;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.Set;
import java.util.TreeSet;
import java.util.regex.Pattern;
import java.util.stream.Stream;

/**
 * Pinned verifier entry points and the receipt contract each one must meet before a
 * "verified" receipt counts (Codex re-review of c1f5ff2, blocker 2). The same checks run on a
 * fresh receipt and on one adopted after a crash.
 * <ul>
 *   <li>{@code runner/verify-candidate} (legacy one-file demo, PR 6 contract): schema 1, exactly
 *       the stages admission, compile and contract, all passed, 1,072 cases, the canonical empty Git tree and the runner's trusted input digests.</li>
 *   <li>{@code scenarios/<this scenario>/contract/verify[-name]} (PR 23 contract library): schema 2,
 *       the seven stages (baseline build skipped only for greenfield), bwrap isolation, the
 *       scenario's kind and fixture, the selected clarification answer and its revised requirement,
 *       the exact required check IDs pinned in {@code resources/contracts/}, all passing and hashed
 *       into {@code checksSha256}, every trusted verifier file equal to the copy in the verifier
 *       root, and the baseline manifest equal to the one computed from the captured base commit.</li>
 * </ul>
 * Any other verifier path is refused.
 */
final class Contracts {
    enum Profile { RUNNER_V1, CONTRACT_LIB_V2 }

    static final String RUNNER = "runner/verify-candidate";
    private static final Pattern CONTRACT_LIB = Pattern.compile("scenarios/([a-z0-9-]+)/contract/(verify(?:-[a-z0-9-]+)?)");
    static final List<String> V2_STAGES = List.of("admission", "isolation", "baselineBuild", "build", "moduleTests", "app", "contract");

    private static final ObjectReader EVIDENCE = RunStore.JSON.reader()
            .with(DeserializationFeature.FAIL_ON_READING_DUP_TREE_KEY, DeserializationFeature.FAIL_ON_TRAILING_TOKENS);

    static JsonNode readEvidence(byte[] data) throws IOException {
        JsonNode evidence = EVIDENCE.readTree(data);
        if (evidence == null || !evidence.isObject()) {
            throw new IOException("evidence must contain one JSON object");
        }
        return evidence;
    }

    private Contracts() {
    }

    /** The receipt contract for a verifier entry point, or null when the path is not pinned for this scenario. */
    static Profile profile(String verifier, String scenarioId) {
        if (RUNNER.equals(verifier)) {
            return Profile.RUNNER_V1;
        }
        var m = CONTRACT_LIB.matcher(verifier);
        return m.matches() && m.group(1).equals(scenarioId) ? Profile.CONTRACT_LIB_V2 : null;
    }

    /** What the engine expects of this run's receipt. */
    record Expect(Scenario scenario, String verifier, String answer, String requirementSha256, String baseTree,
                  String baselineManifestSha256, Path verifierRoot) {
    }

    /** Null when a verified receipt meets its pinned contract, else what is wrong. */
    static String verifiedProblem(JsonNode r, Path folder, Expect e) throws IOException {
        Profile p = profile(e.verifier(), e.scenario().id());
        if (p == null) {
            return "verifier " + e.verifier() + " is not a pinned entry point for scenario " + e.scenario().id();
        }
        return p == Profile.RUNNER_V1 ? runnerV1(r, e) : contractLibV2(r, folder, e);
    }

    private static String runnerV1(JsonNode r, Expect e) throws IOException {
        JsonNode st = r.path("stages");
        if (r.path("schema").intValue() != 1 || !r.path("schema").isInt()) {
            return "receipt schema is not 1";
        }
        if (!st.isObject() || st.size() != 3 || !"passed".equals(st.path("admission").textValue())
                || !"passed".equals(st.path("compile").textValue()) || !"passed".equals(st.path("contract").textValue())) {
            return "receipt stages are not exactly admission, compile and contract, all passed";
        }
        if (!r.path("caseCount").isInt() || r.path("caseCount").intValue() != 1072) {
            return "receipt does not cover the 1,072 pinned cases";
        }
        if (!Git.EMPTY_TREE.equals(e.baseTree()) || !Git.EMPTY_TREE.equals(r.path("baselineGitTree").textValue())) {
            return "schema-1 verification requires the empty Git tree in both the plan and the receipt";
        }
        Map<String, String> expected = runnerHashes(e.verifierRoot());
        JsonNode listed = r.path("trustedFilesSha256");
        if (expected.containsValue("missing") || !listed.isObject() || listed.size() != expected.size()) {
            return "trusted runner files differ from the verifier root";
        }
        for (var file : expected.entrySet()) {
            if (!file.getValue().equals(listed.path(file.getKey()).textValue())) {
                return "trusted runner file " + file.getKey() + " differs from the verifier root";
            }
        }
        return null;
    }

    /** Inputs snapshotted by runner/verify-candidate, including all Java helpers beside its isolation launcher. */
    static Set<String> runnerFiles(Path root) throws IOException {
        var files = new TreeSet<>(List.of(RUNNER, "runner/admit_candidate.py", "runner/Probe.java",
                "runner/candidate_oracle.py", "runner/isolation/launcher.py", "runner/isolation/Compile.java"));
        Path isolation = root.resolve("runner/isolation");
        if (Files.isDirectory(isolation)) {
            try (var helpers = Files.newDirectoryStream(isolation, "*.java")) {
                for (Path helper : helpers) files.add("runner/isolation/" + helper.getFileName());
            }
        }
        return files;
    }

    private static Map<String, String> runnerHashes(Path root) throws IOException {
        Map<String, String> hashes = new TreeMap<>();
        for (String name : runnerFiles(root)) {
            Path file = root.resolve(name);
            hashes.put(name, Files.isRegularFile(file, LinkOption.NOFOLLOW_LINKS) ? Digests.sha256(file) : "missing");
        }
        return hashes;
    }

    private static String contractLibV2(JsonNode r, Path folder, Expect e) throws IOException {
        Scenario s = e.scenario();
        if (!r.path("schema").isInt() || r.path("schema").intValue() != 2) {
            return "receipt schema is not 2";
        }
        JsonNode st = r.path("stages");
        if (!st.isObject() || st.size() != V2_STAGES.size()) {
            return "receipt stages are not exactly " + V2_STAGES;
        }
        for (String name : V2_STAGES) {
            String v = st.path(name).asText();
            String expected = name.equals("baselineBuild") && "greenfield".equals(s.kind()) ? "skipped" : "passed";
            if (!expected.equals(v)) {
                return "receipt says verified but stage " + name + " is " + (v.isEmpty() ? "missing" : v);
            }
        }
        if (!"bwrap".equals(r.path("isolation").textValue())) {
            return "receipt does not show bwrap isolation";
        }
        if (!s.kind().equals(r.path("scenarioKind").textValue()) || !s.id().equals(r.path("fixture").textValue())) {
            return "receipt is for a different scenario or kind";
        }
        String verifierName = e.verifier().substring(e.verifier().lastIndexOf('/') + 1);
        if (!verifierName.equals(r.path("verifier").textValue())) {
            return "receipt names verifier " + r.path("verifier").asText() + ", selected " + verifierName;
        }
        if (!e.requirementSha256().equals(r.path("requirementSha256").textValue())) {
            return "verifier judged a different requirement (digest mismatch)";
        }
        JsonNode answer = r.path("answer");
        if (e.answer() == null ? !answer.isNull() : !e.answer().equals(answer.textValue())) {
            return "receipt answer differs from the selected answer " + e.answer();
        }
        if (e.answer() != null) {
            Path revised = s.replaySource(e.answer()).resolve("requirements.json");
            if (!Files.isRegularFile(revised) || !Digests.sha256(revised).equals(r.path("revisedRequirementSha256").textValue())) {
                return "receipt's revised requirement does not match the selected answer's";
            }
        } else if (!r.path("revisedRequirementSha256").isNull()) {
            return "receipt has a revised requirement but no answer was selected";
        }
        JsonNode pin = pinned(s.id(), e.answer());
        if (pin == null) {
            return "no required-check list is pinned for " + s.id() + (e.answer() == null ? "" : "@" + e.answer());
        }
        if (!pin.path("verifier").asText().equals(verifierName) || !pin.path("checkProfile").equals(r.path("checkProfile"))) {
            return "receipt check profile differs from the pinned contract";
        }
        Path checksFile = folder.resolve("checks.json");
        if (!Files.isRegularFile(checksFile, LinkOption.NOFOLLOW_LINKS)) {
            return "checks.json is missing or is not a regular file";
        }
        byte[] checkBytes;
        try (var input = Files.newInputStream(checksFile, LinkOption.NOFOLLOW_LINKS)) {
            checkBytes = input.readAllBytes();
        }
        if (!Digests.sha256(checkBytes).equals(r.path("checksSha256").textValue())) {
            return "checks.json does not match the receipt's checksSha256";
        }
        JsonNode module = r.path("moduleTests");
        if (!integer(r, "buildExit", 0) || !integer(module, "exit", 0) || !integer(module, "errors", 0)
                || !integer(module, "failures", 0) || !integer(module, "skipped", 0)
                || !module.path("suites").isInt() || module.get("suites").intValue() < 1
                || !module.path("run").isInt() || module.get("run").intValue() < 1) {
            return "receipt does not record a successful build and completed module tests";
        }
        Set<String> required = new TreeSet<>();
        pin.path("requiredChecks").forEach(n -> required.add(n.asText()));
        Set<String> ran = new TreeSet<>();
        JsonNode rows = readEvidence(checkBytes).path("checks");
        if (!rows.isArray() || rows.size() != required.size()) {
            return "checks.json does not contain the required number of check rows";
        }
        for (JsonNode row : rows) {
            String id = row.path("id").textValue();
            if (id == null || !required.contains(id) || !ran.add(id)) {
                return "missing, duplicate or unexpected check ID: " + id;
            }
            if (!"pass".equals(row.path("result").textValue()) || !"".equals(row.path("reason").textValue())
                    || !integer(row, "stage", stageOf(id))) {
                return "check " + id + " has an unexpected stage, result or reason";
            }
        }
        if (!integer(r, "caseCount", required.size()) || !integer(r, "passedCount", required.size())
                || !r.path("failedChecks").isArray() || !r.get("failedChecks").isEmpty()) {
            return "receipt case counts do not match its checks";
        }
        String trust = trustedFilesProblem(r, pin.path("checkProfile").path("stages"), e);
        if (trust != null) {
            return trust;
        }
        if (!e.baselineManifestSha256().equals(r.path("baselineManifestSha256").textValue())) {
            return "verifier built baseline manifest " + r.path("baselineManifestSha256").asText()
                    + " but the captured base commit has " + e.baselineManifestSha256();
        }
        return null;
    }

    private static boolean integer(JsonNode node, String field, int value) {
        return node.path(field).isInt() && node.get(field).intValue() == value;
    }

    private static int stageOf(String id) {
        if (id.startsWith("s1.")) return 1;
        if (id.startsWith("s2.")) return 2;
        if (id.startsWith("s3.")) return 3;
        if (id.startsWith("s4.")) return 4;
        if (id.startsWith("s5.")) return 5;
        return switch (id) {
            case "r.links_survive_restart", "u.seeded_links_kept", "u.legacy_destination_not_revalidated" -> 1;
            case "r.clicks_survive_restart", "u.seeded_clicks_retained" -> 2;
            default -> throw new IllegalStateException("no stage defined for pinned check " + id);
        };
    }

    /** The contract library modules each verifier imports from its private snapshot (LIB_FILES in contract/verify). */
    static final List<String> LIB_FILES = List.of("admission.py", "checks.py", "client.py", "containment.py", "db.py",
            "harness.py", "importer.py", "launcher.py", "sandbox.py");

    static List<String> verifierModules(String scenarioId) {
        if ("labeled-links".equals(scenarioId)) {
            return Stream.concat(LIB_FILES.stream(), Stream.of("label_checks.py")).toList();
        }
        if (!"protected-links".equals(scenarioId)) return LIB_FILES;
        return Stream.concat(LIB_FILES.stream(), Stream.of("source_checks.py")).toList();
    }

    private static String trustedFilesProblem(JsonNode receipt, JsonNode stages, Expect e) throws IOException {
        JsonNode listed = receipt.path("trustedFilesSha256");
        JsonNode reviewer = receipt.path("reviewerTests").path("files");
        if (!listed.isObject() || !reviewer.isObject()) {
            return "receipt lacks trusted verifier or reviewer file digests";
        }
        Set<String> needed = new TreeSet<>();
        needed.add(e.verifier());
        for (String name : verifierModules(e.scenario().id())) {
            needed.add("scenarios/contract-lib/" + name);
        }
        int reviewerCount = 0;
        Path reviewerRoot = e.verifierRoot().resolve("scenarios/contract-lib/reviewer-tests");
        for (JsonNode stage : stages) {
            Path dir = reviewerRoot.resolve("stage" + stage.intValue());
            if (!Files.isDirectory(dir)) continue;
            try (var sources = Files.newDirectoryStream(dir, "*.java")) {
                for (Path source : sources) {
                    String path = e.verifierRoot().relativize(source).toString().replace(source.getFileSystem().getSeparator(), "/");
                    if (!reviewer.has(path) || !reviewer.path(path).equals(listed.path(path))) {
                        return "receipt omits or disagrees on reviewer source " + path;
                    }
                    needed.add(path);
                    reviewerCount++;
                }
            }
        }
        if (reviewer.size() != reviewerCount || listed.size() != needed.size() || !needed.stream().allMatch(listed::has)) {
            return "trusted verifier files differ from the selected verifier and reviewer sources";
        }
        for (var it = listed.fields(); it.hasNext(); ) {
            var f = it.next();
            Path file = e.verifierRoot().resolve(f.getKey()).normalize();
            if (!file.startsWith(e.verifierRoot()) || !Files.isRegularFile(file) || !Digests.sha256(file).equals(f.getValue().asText())) {
                return "trusted verifier file " + f.getKey() + " differs from the verifier root";
            }
        }
        return null;
    }

    /**
     * The verifier policy a result was judged under: the selected entry point, the contract-library
     * modules it snapshots, every reviewer-owned test suite and the engine's pinned contract, each by
     * sha256, hashed together. The test task records it, and release refuses a candidate whose policy
     * changed since verification (Codex re-review of c1f5ff2, blocker 2: policy in the reuse key).
     */
    static String policyDigest(Path verifierRoot, String verifier, String scenarioId, String answer) throws IOException {
        return policyDigest(verifierRoot, verifier, scenarioId, answer, null);
    }

    /** For a verified schema-1 receipt, retain the exact helper bytes already validated even if the root changes. */
    static String policyDigest(Path verifierRoot, String verifier, String scenarioId, String answer, JsonNode verifiedReceipt)
            throws IOException {
        Map<String, String> parts = new TreeMap<>();
        for (String validator : List.of("Contracts.class", "VerifyTask.class")) {
            try (InputStream code = Contracts.class.getResourceAsStream(validator)) {
                if (code == null) throw new IOException("missing packaged receipt validator " + validator);
                parts.put(validator, Digests.sha256(code.readAllBytes()));
            }
        }
        if (profile(verifier, scenarioId) == Profile.RUNNER_V1) {
            if (verifiedReceipt == null) {
                parts.putAll(runnerHashes(verifierRoot));
            } else {
                verifiedReceipt.path("trustedFilesSha256").fields()
                        .forEachRemaining(entry -> parts.put(entry.getKey(), entry.getValue().textValue()));
            }
            return Digests.sha256(RunStore.json(parts).getBytes(StandardCharsets.UTF_8));
        }
        Path entry = verifierRoot.resolve(verifier).normalize();
        parts.put(verifier, Files.isRegularFile(entry) ? Digests.sha256(entry) : "missing");
        if (profile(verifier, scenarioId) == Profile.CONTRACT_LIB_V2) {
            for (String name : verifierModules(scenarioId)) {
                Path f = verifierRoot.resolve("scenarios/contract-lib").resolve(name);
                parts.put("scenarios/contract-lib/" + name, Files.isRegularFile(f) ? Digests.sha256(f) : "missing");
            }
            Path reviewer = verifierRoot.resolve("scenarios/contract-lib/reviewer-tests");
            if (Files.isDirectory(reviewer)) {
                try (Stream<Path> files = Files.walk(reviewer)) {
                    for (Path f : files.filter(Files::isRegularFile).sorted().toList()) {
                        parts.put(verifierRoot.relativize(f).toString(), Digests.sha256(f));
                    }
                }
            }
            JsonNode pinned = pinned(scenarioId, answer);
            parts.put("contract", pinned == null ? "missing" : Digests.sha256(RunStore.json(pinned).getBytes(StandardCharsets.UTF_8)));
        }
        return Digests.sha256(RunStore.json(parts).getBytes(StandardCharsets.UTF_8));
    }

    /** The pinned contract for a scenario and answer, from the engine's own resources. */
    static JsonNode pinned(String scenarioId, String answer) throws IOException {
        String name = "/contracts/" + scenarioId + (answer == null ? "" : "@" + answer) + ".json";
        try (InputStream in = Contracts.class.getResourceAsStream(name)) {
            return in == null ? null : RunStore.JSON.readTree(new String(in.readAllBytes(), StandardCharsets.UTF_8));
        }
    }
}
