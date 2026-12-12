package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeSet;
import org.springframework.stereotype.Component;

/**
 * Implementation, replayed: reads a recorded or hand-written proposal fixture instead of
 * calling a provider. It copies the exact bytes into the attempt's directory and binds
 * their digest; later tasks read that copy, never the original path. Exit gate: the
 * fixture is for this requirement and its diff touches only this task's target paths.
 */
@Component
class ReplayProposalTask implements TaskHandler {
    static final int MAX_BYTES = 256 * 1024;

    @Override
    public String kind() {
        return "replay-proposal";
    }

    @Override
    public TaskOutcome run(TaskContext ctx) throws Exception {
        return load(ctx, "replay");
    }

    static TaskOutcome load(TaskContext ctx, String origin) throws Exception {
        JsonNode p = TaskGraph.effectiveParams(ctx.params());
        Path source = Path.of(p.path("fixture").asText());
        boolean overridden = ctx.params().path("override").has("fixture");
        if (!source.isAbsolute() || !Files.isRegularFile(source) || Files.size(source) > MAX_BYTES) {
            return new TaskOutcome.Failed("proposal fixture missing, not absolute or larger than " + MAX_BYTES + " bytes");
        }
        byte[] bytes = Files.readAllBytes(source);
        String sha = Digests.sha256(bytes);
        if (!sha.equals(p.path("fixtureSha256").asText())) {
            return new TaskOutcome.Failed("fixture changed after it was " + (overridden ? "named in the re-plan" : "planned")
                    + "; re-plan to pick it up");
        }
        TestHooks.pause(ctx, "slow-proposals");
        return bind(ctx, bytes, origin, source.toString());
    }

    /** Checks a proposal and binds a private copy. Shared with the live handler. */
    static TaskOutcome bind(TaskContext ctx, byte[] bytes, String origin, String from) throws Exception {
        JsonNode proposal = RunStore.JSON.readTree(bytes);
        String sha = Digests.sha256(bytes);
        String fixture = ctx.scenario().fixtureId(ctx.run().requirementText());
        if (!fixture.equals(proposal.path("fixture").asText()) || !proposal.path("candidateDiff").isTextual()) {
            return new TaskOutcome.Rejected("proposal is for a different requirement or has no candidateDiff",
                    RunStore.map("proposalSha256", sha));
        }
        // A part that names its requirement or clarification answer must name this run's
        // (Codex re-review of c1f5ff2, blocker 2); integration then carries them into the whole.
        if (proposal.has("requirementSha256") && !ctx.run().requirementSha256().equals(proposal.path("requirementSha256").asText())) {
            return new TaskOutcome.Rejected("proposal names a different requirement digest", RunStore.map("proposalSha256", sha));
        }
        if (proposal.has("answer") && !java.util.Objects.equals(ctx.run().clarification(),
                proposal.path("answer").isTextual() ? proposal.path("answer").asText() : null)) {
            return new TaskOutcome.Rejected("proposal is for clarification answer " + proposal.path("answer").asText()
                    + ", the run selected " + ctx.run().clarification(), RunStore.map("proposalSha256", sha));
        }
        List<String> allowed = new ArrayList<>();
        TaskGraph.effectiveParams(ctx.params()).path("targetPaths").forEach(n -> allowed.add(n.asText()));
        List<String> touched = touched(proposal.path("candidateDiff").asText());
        for (String path : touched) {
            String why = Policy.refusal(path, allowed);
            if (why != null) {
                return new TaskOutcome.Rejected("policy: " + why, RunStore.map("proposalSha256", sha, "touched", touched));
            }
        }
        if (touched.isEmpty()) {
            return new TaskOutcome.Rejected("proposal changes no file", RunStore.map("proposalSha256", sha));
        }
        Files.createDirectories(ctx.workDir());
        Path copy = ctx.workDir().resolve("proposal.json");
        Files.write(copy, bytes);
        return new TaskOutcome.Success(RunStore.map("source", origin, "from", printable(from, 300), "proposalPath", copy.toString(),
                "proposalSha256", sha, "touched", touched, "model", printable(proposal.path("model").asText(""), 100),
                "provenance", printable(proposal.path("provenance").asText(""), 300)));
    }

    /** Files a unified diff names (both sides), without a/ b/ prefixes; /dev/null ignored. */
    static List<String> touched(String diff) {
        TreeSet<String> out = new TreeSet<>();
        for (String line : diff.split("\n")) {
            if (line.startsWith("+++ ") || line.startsWith("--- ")) {
                String path = line.substring(4).split("\t")[0].strip();
                if (path.equals("/dev/null")) {
                    continue;
                }
                if (path.startsWith("a/") || path.startsWith("b/")) {
                    path = path.substring(2);
                }
                out.add(path);
            }
        }
        return List.copyOf(out);
    }

    /** Fixture text is untrusted: keep printable characters only, bounded, before it reaches the database. */
    static String printable(String raw, int max) {
        String clean = raw.codePoints().filter(c -> c >= 0x20 && c != 0x7f && !Character.isISOControl(c)
                        && Character.getType(c) != Character.FORMAT && Character.getType(c) != Character.SURROGATE)
                .collect(StringBuilder::new, StringBuilder::appendCodePoint, StringBuilder::append).toString();
        return clean.length() > max ? clean.substring(0, max) : clean;
    }

}
