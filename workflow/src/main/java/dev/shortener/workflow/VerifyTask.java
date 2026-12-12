package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.stream.Stream;
import org.springframework.stereotype.Component;

/**
 * Testing stage: runs the scenario's trusted verifier (for greenfield, Codex's isolated
 * {@code runner/verify-candidate}: admission, compilation and the parent-owned contract in a
 * bubblewrap + seccomp sandbox with no network). This task never judges the candidate
 * itself; it checks the receipt is complete, consistent and about this requirement, and
 * that every admitted file matches its digest.
 *
 * <p>Crash safety: the receipt directory is private to the attempt. A recovering attempt
 * kills a verifier the dead runner left behind, then adopts a finished receipt instead of
 * running the candidate again.
 */
@Component
class VerifyTask implements TaskHandler {
    private final WorkflowSettings settings;
    private final RunStore store;

    VerifyTask(WorkflowSettings settings, RunStore store) {
        this.settings = settings;
        this.store = store;
    }

    @Override
    public String kind() {
        return "verify";
    }

    @Override
    public TaskOutcome run(TaskContext ctx) throws Exception {
        RunRecord run = ctx.run();
        JsonNode design = ctx.dep("design");
        JsonNode integrated = ctx.dep("integrate");
        Path proposal = Path.of(integrated.path("proposalPath").asText());
        if (!Digests.sha256(proposal).equals(integrated.path("proposalSha256").asText())) {
            return new TaskOutcome.Failed("integrated proposal changed on disk after it was bound");
        }
        Path script = settings.verifierRoot().resolve(design.path("verifier").asText()).normalize();
        if (!script.startsWith(settings.verifierRoot()) || !Files.isRegularFile(script)) {
            return new TaskOutcome.Blocked("verifier not installed at " + script);
        }
        Path receipts = ctx.workDir().resolve("receipts");
        Files.createDirectories(receipts);
        Path pidFile = ctx.workDir().resolve("verifier.pid");
        List<Path> finished = new ArrayList<>();
        if (ctx.recovering()) {
            // A recovering claim looks in the earlier claims' directories of this attempt: it stops a verifier
            // the dead runner left behind, then adopts a receipt it finished. It never writes there.
            for (Path claim : earlierClaims(ctx.workDir())) {
                Path theirs = claim.resolve("receipts");
                if (Processes.killOrphan(claim.resolve("verifier.pid"), theirs.toString())) {
                    store.event(run.id(), "workflow", "VERIFIER_ORPHAN_KILLED", run.state(), run.state(), Map.of("attempt", ctx.attempt()));
                }
                if (Files.isDirectory(theirs)) {
                    finished.addAll(finishedReceipts(theirs));
                }
            }
        }
        finished.addAll(finishedReceipts(receipts));
        if (ctx.recovering() && finished.size() == 1) {
            store.event(run.id(), "workflow", "VERIFIER_RECEIPT_ADOPTED", run.state(), run.state(),
                    Map.of("attempt", ctx.attempt(), "receipt", finished.get(0).toString()));
            return judge(ctx, finished.get(0), null);
        }
        if (!finished.isEmpty()) {
            return new TaskOutcome.Blocked(finished.size() + " finished receipts in this attempt's directory; retrying in a new one");
        }
        List<String> argv = new ArrayList<>(settings.trustedCommand("verify", design.path("verifier").asText(),
                List.of(proposal.toString(), "--runs", receipts.toString())));
        // No --baseline: the verifier binds the scenario's own trusted baseline itself and
        // refuses any other directory; the engine's materialized copy is not trusted input to it.
        if (design.path("answer").isTextual()) {
            argv.addAll(List.of("--answer", design.path("answer").asText()));
        }
        Map<String, String> env = settings.verifierEnv(ctx.workDir());
        store.event(run.id(), "workflow", "VERIFIER_INVOKED", run.state(), run.state(),
                Map.of("attempt", ctx.attempt(), "script", script.toString()));
        Processes.Result result = Processes.run(argv, settings.verifierRoot(), env, null, settings.verifierTimeout(),
                ctx.workDir().resolve("verifier-console.txt"), pidFile);
        if (result.timedOut()) {
            return new TaskOutcome.Blocked("verifier exceeded " + settings.verifierTimeout().toSeconds() + "s and was killed");
        }
        finished = finishedReceipts(receipts);
        if (finished.size() != 1) {
            Files.write(ctx.workDir().resolve("verifier-stderr.txt"), result.stderr());
            String why = "verifier exited " + result.exit() + " without exactly one finished receipt";
            String stderr = new String(result.stderr(), StandardCharsets.UTF_8);
            // Expose the trusted launcher's fixed preflight messages, never arbitrary candidate output.
            for (String line : stderr.lines().toList()) {
                if (line.startsWith("trusted launcher refused: ")) {
                    String category = line.contains("closed to group/other writes") ? "ownership or permissions"
                            : line.contains("could not read its own input") ? "caller input or output"
                            : line.contains("must be") ? "invalid launcher configuration" : "launcher preflight";
                    why += " (" + category + ")";
                    break;
                }
            }
            return new TaskOutcome.Blocked(why);
        }
        return judge(ctx, finished.get(0), result.exit());
    }

    private TaskOutcome judge(TaskContext ctx, Path receiptFile, Integer exit) throws IOException {
        byte[] bytes = Files.readAllBytes(receiptFile);
        String evidence = Digests.sha256(bytes);
        Path folder = receiptFile.getParent();
        String recorded = Files.readString(folder.resolve("receipt.sha256"), StandardCharsets.US_ASCII).split("\\s+")[0];
        if (!recorded.equals(evidence)) {
            return new TaskOutcome.Failed("receipt does not match its own digest file");
        }
        JsonNode r = Contracts.readEvidence(bytes);
        String state = r.path("state").asText();
        if (!ctx.run().requirementSha256().equals(r.path("requirementSha256").asText())) {
            return new TaskOutcome.Failed("verifier judged a different requirement (digest mismatch)");
        }
        if (!ctx.dep("design").path("fixture").asText().equals(r.path("fixture").asText())) {
            return new TaskOutcome.Failed("verifier judged a different fixture");
        }
        Integer expectedExit = switch (state) {
            case "verified" -> 0;
            case "rejected" -> 1;
            case "blocked" -> 2;
            default -> null;
        };
        if (expectedExit == null || (exit != null && !exit.equals(expectedExit))) {
            return new TaskOutcome.Failed("verifier exit code and receipt state disagree");
        }
        // The verifier must have judged exactly the proposed patch (it hashes candidateDiff as UTF-8).
        Path proposal = Path.of(ctx.dep("integrate").path("proposalPath").asText());
        String proposed = Digests.sha256(RunStore.JSON.readTree(Files.readAllBytes(proposal)).path("candidateDiff").asText()
                .getBytes(StandardCharsets.UTF_8));
        if (r.has("patchSha256") && !proposed.equals(r.path("patchSha256").asText())) {
            return new TaskOutcome.Failed("verifier judged a different patch than the one proposed");
        }
        Map<String, Object> out = RunStore.map("receiptPath", receiptFile.toString(), "evidenceSha256", evidence,
                "verifierRunId", r.path("runId").asText(), "verdict", state,
                "reason", ReplayProposalTask.printable(r.path("reason").asText(), 500),
                "stages", RunStore.JSON.convertValue(r.path("stages"), Map.class));
        String boundTree = ctx.dep("baseline").path("baseTree").asText();
        if (r.path("baselineGitTree").isTextual() && !boundTree.equals(r.path("baselineGitTree").asText())) {
            return new TaskOutcome.Failed("verifier judged base tree " + r.path("baselineGitTree").asText() + ", bound " + boundTree);
        }
        if (state.equals("blocked")) {
            return new TaskOutcome.Blocked("verifier blocked: " + r.path("reason").asText());
        }
        if (state.equals("rejected")) {
            return new TaskOutcome.Rejected("candidate rejected by the verifier: " + r.path("reason").asText(), out);
        }
        JsonNode design = ctx.dep("design");
        JsonNode base = ctx.dep("baseline");
        String problem = Contracts.verifiedProblem(r, folder, new Contracts.Expect(ctx.scenario(), design.path("verifier").asText(),
                design.path("answer").isTextual() ? design.path("answer").asText() : null, ctx.run().requirementSha256(),
                base.path("baseTree").asText(), base.path("baselineManifestSha256").asText(), settings.verifierRoot()));
        if (problem != null) {
            return new TaskOutcome.Failed(problem);
        }
        if (design.path("answer").isTextual() && design.path("analysisSha256").isTextual()
                && Contracts.profile(design.path("verifier").asText(), ctx.scenario().id()) == Contracts.Profile.CONTRACT_LIB_V2
                && !design.path("analysisSha256").asText().equals(r.path("revisedRequirementSha256").textValue())) {
            return new TaskOutcome.Failed("selected analysis differs from the verified revised requirement");
        }
        out.put("verifier", design.path("verifier").asText());
        if (design.path("answer").isTextual()) {
            out.put("answer", design.path("answer").asText());
            if (Contracts.profile(design.path("verifier").asText(), ctx.scenario().id()) == Contracts.Profile.CONTRACT_LIB_V2) {
                out.put("revisedRequirementSha256", r.get("revisedRequirementSha256").textValue());
            }
        }
        out.put("verifierPolicySha256", Contracts.policyDigest(settings.verifierRoot(), design.path("verifier").asText(),
                ctx.scenario().id(), design.path("answer").isTextual() ? design.path("answer").asText() : null, r));
        out.put("caseCount", r.path("caseCount").intValue());
        out.put("isolation", r.path("isolation").asText("none (legacy runner contract)"));
        if (r.path("baselineManifestSha256").isTextual()) {
            out.put("baselineManifestSha256", r.path("baselineManifestSha256").asText());
        }
        String candidate = r.path("candidateSha256").asText();
        String patch = r.path("patchSha256").asText();
        if (!Digests.isDigest(candidate) || !Digests.isDigest(patch) || !patch.equals(proposed) || !Files.isRegularFile(folder.resolve("candidate.patch"))
                || !Digests.sha256(folder.resolve("candidate.patch")).equals(patch)) {
            return new TaskOutcome.Failed("receipt digests missing or the patch does not match");
        }
        TreeSet<String> expected = new TreeSet<>();
        ctx.dep("integrate").path("files").forEach(n -> expected.add(n.asText()));
        List<String> allowed = new ArrayList<>();
        ctx.dep("design").path("targetPaths").forEach(n -> allowed.add(n.asText()));
        Map<String, Object> admitted = new TreeMap<>();
        if (r.path("admittedFiles").isObject()) {
            for (var it = r.path("admittedFiles").fields(); it.hasNext(); ) {
                var e = it.next();
                String why = Policy.refusal(e.getKey(), allowed);
                Path file = folder.resolve("files").resolve(e.getKey()).normalize();
                if (why != null || !file.startsWith(folder.resolve("files")) || !Files.isRegularFile(file)
                        || !Digests.sha256(file).equals(e.getValue().asText())) {
                    return new TaskOutcome.Failed("admitted file " + e.getKey() + " is outside policy or does not match its digest");
                }
                admitted.put(e.getKey(), RunStore.map("sha256", e.getValue().asText(), "file", file.toString()));
            }
        } else {
            if (expected.size() != 1) {
                return new TaskOutcome.Failed("a multi-file change needs admittedFiles in the receipt");
            }
            String path = expected.first();
            Path file = folder.resolve(Path.of(path).getFileName().toString());
            if (!Files.isRegularFile(file) || !Digests.sha256(file).equals(candidate)) {
                return new TaskOutcome.Failed("admitted source does not match the receipt's candidate digest");
            }
            admitted.put(path, RunStore.map("sha256", candidate, "file", file.toString()));
        }
        if (r.path("admittedFiles").isObject() && !candidate.equals(canonical(admitted))) {
            return new TaskOutcome.Failed("receipt's candidate digest does not cover its admitted files");
        }
        if (!admitted.keySet().equals(expected)) {
            return new TaskOutcome.Failed("verifier admitted " + admitted.keySet() + " but the change touches " + expected);
        }
        out.put("candidateSha256", candidate);
        out.put("patchSha256", patch);
        out.put("admittedFiles", admitted);
        return new TaskOutcome.Success(out);
    }

    /** Candidate digest of a multi-file change: SHA-256 over sorted "path\0sha256\n" lines (scenario contract). */
    static String canonical(Map<String, Object> admitted) {
        StringBuilder sb = new StringBuilder();
        for (var e : new TreeMap<>(admitted).entrySet()) {
            @SuppressWarnings("unchecked")
            Map<String, Object> v = (Map<String, Object>) e.getValue();
            sb.append(e.getKey()).append('\0').append(v.get("sha256")).append('\n');
        }
        return Digests.sha256(sb.toString().getBytes(StandardCharsets.UTF_8));
    }

    /** The other claim directories of this attempt (siblings of this claim's directory). */
    static List<Path> earlierClaims(Path workDir) throws IOException {
        Path attempt = workDir.getParent();
        if (attempt == null || !Files.isDirectory(attempt)) {
            return List.of();
        }
        try (Stream<Path> dirs = Files.list(attempt)) {
            return dirs.filter(d -> Files.isDirectory(d) && d.getFileName().toString().startsWith("claim-") && !d.equals(workDir))
                    .sorted().toList();
        }
    }

    /** Receipts the verifier finished (it writes receipt.sha256 only once the state is final). */
    static List<Path> finishedReceipts(Path receipts) throws IOException {
        List<Path> found = new ArrayList<>();
        try (Stream<Path> dirs = Files.list(receipts)) {
            for (Path d : dirs.sorted().toList()) {
                if (Files.isRegularFile(d.resolve("receipt.json")) && Files.isRegularFile(d.resolve("receipt.sha256"))) {
                    found.add(d.resolve("receipt.json"));
                }
            }
        }
        return found;
    }
}
