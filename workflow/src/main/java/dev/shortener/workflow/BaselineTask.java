package dev.shortener.workflow;

import java.nio.file.Path;
import java.util.Map;
import org.springframework.stereotype.Component;

/**
 * Binds the target's base commit before anything is verified, and materializes its
 * tree for the verifier. Release commits on exactly this base and promotion moves main
 * only from it, so the tree promoted is the tree verified (Codex review, finding 2).
 * Not pure: it reads the target's current main. It is re-resolved on every re-plan.
 */
@Component
class BaselineTask implements TaskHandler {
    private final WorkflowSettings settings;

    BaselineTask(WorkflowSettings settings) {
        this.settings = settings;
    }

    @Override
    public String kind() {
        return "baseline";
    }

    @Override
    public boolean pure() {
        return false;
    }

    @Override
    public TaskOutcome run(TaskContext ctx) throws Exception {
        Path target;
        try {
            target = TargetRepo.ensure(settings, ctx.scenario());
        } catch (IllegalStateException e) {
            return new TaskOutcome.Blocked(e.getMessage());
        }
        String base = Git.must(target, "rev-parse", "--verify", "refs/heads/main^{commit}");
        String tree = Git.must(target, "rev-parse", base + "^{tree}");
        boolean declared = ctx.scenario().baselineDir() != null || ctx.scenario().baselineScenario() != null;
        if (!declared && !tree.equals(Git.EMPTY_TREE)) {
            // The verifier for an undeclared baseline judges against an empty tree; staging on files it never saw is refused.
            return new TaskOutcome.Rejected("the scenario verifies against an empty tree but its target already has files at "
                    + base + "; declare a baseline or use a fresh target", RunStore.map("baseCommit", base, "baseTree", tree));
        }
        Map<String, Object> out = RunStore.map("target", target.toString(), "baseCommit", base, "baseTree", tree,
                "declared", declared, "baselineManifestSha256", Git.manifestDigest(target, base));
        if ((Boolean) out.get("declared")) {
            Path dir = ctx.workDir().resolve("baseline");
            TargetRepo.materialize(target, base, dir);
            out.put("baselineDir", dir.toString());
        }
        return new TaskOutcome.Success(out);
    }
}
