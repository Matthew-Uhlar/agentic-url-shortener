package dev.shortener.workflow;

import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.JsonNode;
import java.io.IOException;
import java.nio.file.LinkOption;
import java.util.ArrayList;
import java.util.HashMap;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import org.springframework.stereotype.Component;

/**
 * Post-promotion smoke check: main holds the candidate, every admitted file in main still
 * has its approved digest, and the scenario's pinned smoke script passes against a checkout
 * of main (Codex re-review of c1f5ff2, blocker 5):
 * <ul>
 *   <li>smoke passed: Success.</li>
 *   <li>smoke failed (exit 1, or a digest mismatch): main is restored with a fenced
 *       compare-and-swap only when the previous commit is this target's last-known-good
 *       release (a promoted run whose smoke passed and was never rolled back), and the
 *       restored commit is smoked again. A first release has no prior service: main goes back
 *       to the pre-release base and the rollback says so. Any other previous commit is not
 *       restored; the run stays PROMOTED with the failure recorded for a person.</li>
 *   <li>smoke unavailable (exit 2, timeout, script missing): Blocked, retried, then recorded as
 *       SMOKE_INCONCLUSIVE. An infrastructure error never moves main.</li>
 * </ul>
 * A recovering attempt that finds main already restored reconciles.
 */
@Component
class SmokeTask implements TaskHandler {
    /** The only smoke entry point a service scenario may name. */
    static final String PINNED_SMOKE = "scenarios/contract-lib/smoke.py";

    private final WorkflowSettings settings;
    private final RunStore store;

    SmokeTask(WorkflowSettings settings, RunStore store) {
        this.settings = settings;
        this.store = store;
    }

    @Override
    public String kind() {
        return "smoke";
    }

    @Override
    public boolean pure() {
        return false;
    }

    enum Verdict { PASSED, FAILED, UNAVAILABLE }

    record Check(Verdict verdict, String reason) {
        static final Check PASS = new Check(Verdict.PASSED, null);
    }

    @Override
    public TaskOutcome run(TaskContext ctx) throws Exception {
        RunRecord run = ctx.run();
        JsonNode release = ctx.dep("release");
        if (store.output(run.id(), "promote").hasNonNull("integrityIncident")) {
            return new TaskOutcome.Failed("a recovered promotion has an integrity incident requiring reconciliation");
        }
        Path target = Path.of(release.path("target").asText());
        String candidate = run.candidateCommit();
        String previous = run.baseCommit();
        String main = Git.must(target, "rev-parse", "--verify", "refs/heads/main^{commit}");
        TargetOperation restore = new TargetOperation(target, run, TargetOperation.Kind.RESTORE, candidate, previous);
        RunStore.GoodRelease good = store.goodRelease(target.toString(), run.id());
        if (restore.applied()) {
            return finishRestore(ctx, target, previous, good, restore, "recovered previous restore", true);
        }
        if (!main.equals(candidate)) {
            return new TaskOutcome.Failed("main moved past the candidate; smoke and automatic rollback are not safe");
        }
        Map<String, Object> evidence = RunStore.map("passed", true, "mainCommit", main,
                "files", release.path("admittedFiles").size(), "script", ctx.scenario().smoke());
        Check check = check(ctx, target, candidate, release, "smoke-out", ctx.scenario().smoke(),
                run.scenario(), run.clarification(), evidence);
        switch (check.verdict()) {
            case PASSED -> {
                if (!candidate.equals(Git.must(target, "rev-parse", PromoteTask.TARGET_REF))) {
                    return new TaskOutcome.Failed("main moved during candidate smoke");
                }
                return new TaskOutcome.Success(evidence);
            }
            case UNAVAILABLE -> {
                return new TaskOutcome.Blocked("smoke unavailable: " + check.reason());
            }
            default -> { }
        }
        String failure = check.reason();
        if (good == null ? store.priorPromotion(target.toString(), run.id()) : !good.commit().equals(previous)) {
            return new TaskOutcome.Failed("smoke failed and the previous commit has no matching last-known-good release");
        }
        return finishRestore(ctx, target, previous, good, restore, failure, false);
    }

    private TaskOutcome finishRestore(TaskContext ctx, Path target, String previous, RunStore.GoodRelease good,
                                      TargetOperation restore, String reason, boolean recovered) throws Exception {
        RunRecord run = ctx.run();
        String prior = good == null ? "none" : "last-known-good";
        if (!store.recordedRefMove(run.id(), "TARGET_REF_RESTORED", previous)) {
            store.fencedRefMove(run.id(), ctx.leaseToken(), restore::apply, "TARGET_REF_RESTORED", run.state(),
                    RunStore.map("from", run.candidateCommit(), "to", previous, "reason", reason, "priorService", prior));
        }
        Map<String, Object> out = RunStore.map("passed", false, "reason", reason, "reconciled", recovered,
                "priorService", prior, "restoredCommit", previous);
        String observed = Git.must(target, "rev-parse", "--verify", PromoteTask.TARGET_REF);
        boolean settled = good == null && observed.equals(previous);
        if (!observed.equals(previous)) {
            out.put("mainMovedSince", observed);
            out.put("restoredSmoke", "SUPERSEDED");
            store.event(run.id(), "workflow", "TARGET_MOVED_AFTER_RESTORE", run.state(), run.state(),
                    RunStore.map("restoredCommit", previous, "currentMain", observed));
        } else if (good != null && good.commit().equals(previous)) {
            Map<String, Object> evidence = new HashMap<>();
            Check restored = check(ctx, target, previous, null, "restored-smoke-out", good.script(),
                    good.scenario(), good.answer(), evidence);
            out.put("restoredSmoke", good.script() == null ? "NOT_CONFIGURED" : restored.verdict().name());
            out.put("restoredEvidence", evidence);
            settled = good.script() != null && restored.verdict() == Verdict.PASSED;
            if (restored.reason() != null) out.put("restoredSmokeReason", restored.reason());
        }
        String completedTip = Git.must(target, "rev-parse", PromoteTask.TARGET_REF);
        if (!completedTip.equals(observed)) {
            settled = false;
            out.put("mainMovedSince", completedTip);
            out.put("restoredSmoke", "SUPERSEDED");
            store.event(run.id(), "workflow", "TARGET_MOVED_AFTER_RESTORE", run.state(), run.state(),
                    RunStore.map("restoredCommit", previous, "currentMain", completedTip));
        }
        out.put("targetSettled", settled);
        if (!settled) {
            store.event(run.id(), "workflow", "RESTORED_SERVICE_UNCONFIRMED", run.state(), run.state(), out);
        }
        return new TaskOutcome.RolledBack(reason, run.candidateCommit(), previous, out);
    }

    /** Digest check (when release is given) plus the pinned smoke script against a checkout of commit. */
    private Check check(TaskContext ctx, Path target, String commit, JsonNode release, String outDir,
                        String script, String scenario, String answer, Map<String, Object> evidence) throws Exception {
        if ("enabled".equals(System.getenv("WORKFLOW_TEST_HOOKS")) && Files.exists(settings.home().resolve("force-smoke-failure"))
                && release != null) {
            return new Check(Verdict.FAILED, "forced by test hook");
        }
        if (release != null) {
            for (var it = release.path("admittedFiles").fields(); it.hasNext(); ) {
                var e = it.next();
                byte[] blob = Git.blob(target, commit + ":" + e.getKey());
                if (blob == null || !Digests.sha256(blob).equals(e.getValue().asText())) {
                    return new Check(Verdict.FAILED, "promoted file " + e.getKey() + " does not match its approved digest");
                }
            }
        }
        if (script == null) {
            return Check.PASS;
        }
        if (!PINNED_SMOKE.equals(script)) {
            return new Check(Verdict.UNAVAILABLE, "smoke script " + script + " is not the pinned entry point");
        }
        Path file = settings.verifierRoot().resolve(script).normalize();
        if (!file.startsWith(settings.verifierRoot()) || !Files.isRegularFile(file)) {
            return new Check(Verdict.UNAVAILABLE, "smoke script not installed: " + script);
        }
        Path tree = ctx.workDir().resolve(outDir + "-tree");
        TargetRepo.materialize(target, commit, tree);
        Path out = ctx.workDir().resolve(outDir);
        Path report = out.resolve("smoke.json");
        Files.deleteIfExists(report);
        List<String> args = new ArrayList<>(List.of(tree.toString(), out.toString(), scenario));
        if (answer != null) args.add(answer);
        Processes.Result r = Processes.run(settings.trustedCommand("smoke", script, args), settings.verifierRoot(),
                settings.verifierEnv(ctx.workDir()), null, settings.verifierTimeout(),
                ctx.workDir().resolve(outDir + "-console.txt"), null);
        if (r.timedOut()) {
            return new Check(Verdict.UNAVAILABLE, "smoke script timed out");
        }
        if (r.exit() != 0 && r.exit() != 1) return new Check(Verdict.UNAVAILABLE, "smoke exited " + r.exit());
        String problem = bindReport(report, file.resolveSibling("smoke-profiles.json"), script, scenario, answer,
                evidence, r.exit() == 1);
        if (problem != null) return new Check(Verdict.UNAVAILABLE, problem);
        return r.exit() == 0 ? Check.PASS : new Check(Verdict.FAILED, "profile-bound functional smoke check failed");
    }

    static String bindReport(Path file, Path catalog, String script, String scenario, String answer,
                             Map<String, Object> output, boolean failed) {
        boolean product = "scenarios/contract-lib/smoke.py".equals(script);
        if (!Files.isRegularFile(file, LinkOption.NOFOLLOW_LINKS)) {
            return product ? "product smoke did not produce a regular smoke.json" : null;
        }
        try {
            byte[] bytes = Files.readAllBytes(file);
            if (product) {
                var reader = RunStore.JSON.reader().with(DeserializationFeature.FAIL_ON_READING_DUP_TREE_KEY)
                        .with(DeserializationFeature.FAIL_ON_TRAILING_TOKENS);
                JsonNode receipt = reader.readTree(bytes);
                JsonNode profiles = reader.readTree(Files.readAllBytes(catalog));
                if (!confirmed(receipt, profiles, scenario, answer, failed)) {
                    return "product smoke receipt does not confirm the required checks for this scenario and answer";
                }
            }
            output.put("smokeSha256", Digests.sha256(bytes));
            return null;
        } catch (IOException e) {
            return "could not read smoke receipt or trusted profile";
        }
    }

    private static boolean confirmed(JsonNode receipt, JsonNode catalog, String scenario, String answer, boolean failed) {
        if (receipt == null || catalog == null || !receipt.path("schema").isInt() || receipt.path("schema").intValue() != 1
                || !(failed ? "failed" : "passed").equals(receipt.path("state").textValue()) || !"bwrap".equals(receipt.path("isolation").textValue())
                || !receipt.path("buildExit").isInt() || receipt.path("buildExit").intValue() != 0
                || !Digests.isDigest(receipt.path("jarSha256").textValue())
                || !scenario.equals(receipt.path("scenario").textValue()) || !receipt.path("checks").isArray()) {
            return false;
        }
        for (String stage : List.of("isolation", "build", "moduleTests", "app")) {
            if (!"passed".equals(receipt.path("stages").path(stage).textValue())) return false;
        }
        var tests = receipt.path("moduleTests");
        for (String key : List.of("run", "suites")) {
            if (!tests.path(key).isInt() || tests.path(key).intValue() <= 0) return false;
        }
        for (String key : List.of("failures", "errors", "skipped", "exit")) {
            if (!tests.path(key).isInt() || tests.path(key).intValue() != 0) return false;
        }
        JsonNode recorded = receipt.path("answer");
        if (answer == null ? !recorded.isNull() : answer.isEmpty() || !answer.equals(recorded.textValue())) {
            return false;
        }
        JsonNode core = catalog.path("core");
        JsonNode features = catalog.path("profiles").path(scenario).path(answer == null ? "" : answer);
        if (!core.isObject() || core.isEmpty() || !features.isObject()) return false;
        var expected = new HashMap<String, Integer>();
        for (var group : List.of(core, features)) {
            for (var iter = group.fields(); iter.hasNext();) {
                var entry = iter.next();
                if (!entry.getValue().isInt() || expected.put(entry.getKey(), entry.getValue().intValue()) != null) {
                    return false;
                }
            }
        }
        boolean sawFailure = false;
        for (var check : receipt.path("checks")) {
            var stage = expected.remove(check.path("id").textValue());
            if (stage == null || !check.path("stage").isInt() || stage != check.path("stage").intValue()
                    || !check.path("reason").isTextual()) {
                return false;
            }
            String result = check.path("result").textValue();
            String reason = check.path("reason").textValue();
            if ("fail".equals(result) && !reason.isBlank()) sawFailure = true;
            else if (!"pass".equals(result) || !reason.isEmpty()) return false;
        }
        return expected.isEmpty() && failed == sawFailure;
    }
}
