package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.Map;
import java.util.TreeMap;
import java.util.TreeSet;
import org.springframework.stereotype.Component;

/**
 * Release readiness: the join after testing, security and documentation. Puts the
 * admitted bytes (never the raw diff) into a fresh worktree at the bound base commit,
 * commits exactly those files with a fixed identity and the run's creation time (so a
 * redo yields the same commit id), and writes the evidence manifest the reviewers
 * approve. Its digest is the run's evidence digest. Refuses if the target moved since
 * the base was bound: the tree promoted must be the tree verified.
 */
@Component
class ReleaseTask implements TaskHandler {
    private final WorkflowSettings settings;
    private final RunStore store;

    ReleaseTask(WorkflowSettings settings, RunStore store) {
        this.settings = settings;
        this.store = store;
    }

    @Override
    public String kind() {
        return "release";
    }

    @Override
    public boolean pure() {
        return false;
    }

    @Override
    public TaskOutcome run(TaskContext ctx) throws Exception {
        TestHooks.pause(ctx, "slow-release");
        RunRecord run = ctx.run();
        JsonNode baseline = ctx.dep("baseline");
        JsonNode test = ctx.dep("test");
        String verifiedUnder = test.path("verifierPolicySha256").textValue();
        if (!Digests.isDigest(verifiedUnder)) {
            return new TaskOutcome.Rejected("verification has no bound policy; a new verification is required", Map.of());
        }
        String now = Contracts.policyDigest(settings.verifierRoot(), test.path("verifier").asText(), ctx.scenario().id(),
                test.path("answer").isTextual() ? test.path("answer").textValue() : null);
        if (!now.equals(verifiedUnder)) {
            return new TaskOutcome.Rejected("the verifier policy changed since this candidate was verified; a new verification is required",
                    RunStore.map("verifiedUnder", verifiedUnder, "now", now));
        }
        Path target = Path.of(baseline.path("target").asText());
        String base = baseline.path("baseCommit").asText();
        String current = Git.must(target, "rev-parse", "--verify", "refs/heads/main^{commit}");
        if (!current.equals(base)) {
            return new TaskOutcome.Rejected("stale: the target's main moved since the base was bound; re-plan to verify against "
                    + current, RunStore.map("boundBase", base, "currentMain", current));
        }
        Path worktree = ctx.workDir().resolve("worktree");
        Git.run(target, Map.of(), null, "worktree", "remove", "--force", worktree.toString());
        Git.must(target, "worktree", "prune");
        Git.must(target, "worktree", "add", "--detach", worktree.toString(), base);
        TreeMap<String, String> admitted = new TreeMap<>();
        for (var it = test.path("admittedFiles").fields(); it.hasNext(); ) {
            var e = it.next();
            byte[] bytes = Files.readAllBytes(Path.of(e.getValue().path("file").asText()));
            String sha = e.getValue().path("sha256").asText();
            if (!Digests.sha256(bytes).equals(sha)) {
                return new TaskOutcome.Failed("admitted file " + e.getKey() + " changed after verification");
            }
            Path file = worktree.resolve(e.getKey()).normalize();
            if (!file.startsWith(worktree) || Policy.refusal(e.getKey(), ctx.scenario().targetPaths()) != null) {
                return new TaskOutcome.Failed("admitted path outside policy: " + e.getKey());
            }
            Files.createDirectories(file.getParent());
            Files.write(file, bytes);
            Git.must(worktree, "add", "--", e.getKey());
            admitted.put(e.getKey(), sha);
        }
        TreeSet<String> staged = new TreeSet<>();
        for (String line : Git.must(worktree, "status", "--porcelain=v1", "--untracked-files=all").split("\n")) {
            if (line.isBlank()) {
                continue;
            }
            if (!(line.startsWith("A  ") || line.startsWith("M  "))) {
                return new TaskOutcome.Failed("worktree has an unexpected change: " + line);
            }
            staged.add(line.substring(3));
        }
        if (!staged.equals(admitted.keySet())) {
            return new TaskOutcome.Failed("staged files " + staged + " differ from the admitted files " + admitted.keySet());
        }
        String date = run.createdAt().withOffsetSameInstant(ZoneOffset.UTC).format(DateTimeFormatter.ISO_OFFSET_DATE_TIME);
        String message = "Candidate for workflow run " + run.id() + " (plan revision " + run.planRevision() + ")\n\n"
                + "Requirement-SHA256: " + run.requirementSha256() + "\n"
                + "Patch-SHA256: " + test.path("patchSha256").asText() + "\n"
                + "Candidate-SHA256: " + test.path("candidateSha256").asText() + "\n"
                + "Receipt-SHA256: " + test.path("evidenceSha256").asText() + "\n"
                + "Worker: " + run.worker() + "\n";
        Git.must(worktree, Git.identity("workflow-stage", "stage@workflow.invalid", date), "commit", "--quiet", "--no-verify", "-m", message);
        String commit = Git.must(worktree, "rev-parse", "HEAD");
        for (var e : admitted.entrySet()) {
            byte[] blob = Git.blob(target, commit + ":" + e.getKey());
            if (blob == null || !Digests.sha256(blob).equals(e.getValue())) {
                return new TaskOutcome.Failed("committed blob for " + e.getKey() + " does not match the admitted digest");
            }
        }
        Map<String, Object> manifest = new TreeMap<>();
        manifest.put("run", run.id().toString());
        manifest.put("scenario", ctx.scenario().id());
        manifest.put("planRevision", run.planRevision());
        manifest.put("requirementSha256", run.requirementSha256());
        manifest.put("worker", run.worker());
        manifest.put("baseCommit", base);
        manifest.put("baseTree", baseline.path("baseTree").asText());
        manifest.put("candidateCommit", commit);
        manifest.put("receiptPath", test.path("receiptPath").asText());
        manifest.put("verifierPolicySha256", test.path("verifierPolicySha256").asText(""));
        manifest.put("receiptSha256", test.path("evidenceSha256").asText());
        manifest.put("patchSha256", test.path("patchSha256").asText());
        manifest.put("candidateSha256", test.path("candidateSha256").asText());
        manifest.put("admittedFiles", admitted);
        manifest.put("changeNote", RunStore.map("path", ctx.dep("docs").path("notePath").asText(),
                "sha256", ctx.dep("docs").path("noteSha256").asText()));
        manifest.put("securityFindings", ctx.dep("security").path("findings").size());
        if (test.path("answer").isTextual()) {
            // The clarification answer and the revised requirement it selected, so both approvals bind them.
            String answer = test.path("answer").asText();
            manifest.put("answer", answer);
            if (test.hasNonNull("revisedRequirementSha256")) {
                manifest.put("revisedRequirementSha256", test.get("revisedRequirementSha256").textValue());
            }
        }
        JsonNode impact = ctx.deps().get("impact-check");
        if (impact != null) {
            manifest.put("impactCheck", RunStore.map("path", impact.path("reportPath").asText(),
                    "sha256", impact.path("reportSha256").asText(), "match", impact.path("match").asBoolean(false),
                    "genuinePreEdit", impact.path("genuinePreEdit").asBoolean(false)));
        }
        manifest.put("lineage", new TreeMap<>(ctx.depSha256()));
        JsonNode verifiedReceipt = ReleaseEvidence.boundJson(Path.of(test.path("receiptPath").asText()),
                test.path("evidenceSha256").asText(), "verifier receipt");
        String problem = ReleaseEvidence.supportingProblem(RunStore.JSON.valueToTree(manifest), verifiedReceipt,
                ctx.scenario(), run.clarification());
        if (problem != null) {
            return new TaskOutcome.Rejected(problem, Map.of());
        }
        // Publishing the candidate ref is fenced like every other ref move: a former owner that lost its
        // lease cannot publish over its replacement (Codex re-review of c1f5ff2, blocker 4).
        String candidateRef = "refs/candidates/" + run.id() + "-r" + run.planRevision();
        store.fencedRefMove(run.id(), ctx.leaseToken(), () -> Git.mustUnchecked(target, "update-ref", candidateRef, commit),
                "CANDIDATE_REF_PUBLISHED", run.state(), RunStore.map("ref", candidateRef, "to", commit));

        byte[] bytes = (RunStore.json(manifest) + "\n").getBytes(StandardCharsets.UTF_8);
        Path manifestPath = ctx.workDir().resolve("evidence-manifest.json");
        Files.write(manifestPath, bytes);
        String evidence = Digests.sha256(bytes);
        return new TaskOutcome.Success(RunStore.map("manifestPath", manifestPath.toString(), "evidenceSha256", evidence,
                "receiptPath", test.path("receiptPath").asText(), "receiptSha256", test.path("evidenceSha256").asText(),
                "patchSha256", test.path("patchSha256").asText(), "candidateSha256", test.path("candidateSha256").asText(),
                "admittedFiles", admitted, "baseCommit", base, "candidateCommit", commit, "target", target.toString()));
    }
}
