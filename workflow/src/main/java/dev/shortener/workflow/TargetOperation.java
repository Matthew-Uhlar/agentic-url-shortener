package dev.shortener.workflow;

import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.Map;

/** The target ref and its immutable per-run operation markers share one Git transaction. */
record TargetOperation(Path target, RunRecord run, Kind kind, String from, String to) {
    enum Kind { PROMOTE, RESTORE }

    private String prefix() {
        return "refs/workflow-operations/" + run.id() + "/r" + run.planRevision() + "/" + kind + "/";
    }

    boolean applied() throws IOException, InterruptedException {
        Git.Result old = Git.run(target, Map.of(), null, "rev-parse", "--verify", "--quiet", prefix() + "from");
        Git.Result next = Git.run(target, Map.of(), null, "rev-parse", "--verify", "--quiet", prefix() + "to");
        if (old.exit() == 1 && next.exit() == 1) return false;
        if (old.exit() == 0 && next.exit() == 0 && from.equals(old.line()) && to.equals(next.line())) return true;
        throw new IOException("Target operation markers are unreadable or disagree with the planned move");
    }

    void apply() {
        try {
            if (applied()) return;
            String commands = "start\nupdate refs/heads/main " + to + " " + from
                    + "\ncreate " + prefix() + "from " + from + "\ncreate " + prefix() + "to " + to
                    + "\nprepare\ncommit\n";
            Git.Result result = Git.run(target, Map.of(), commands.getBytes(StandardCharsets.US_ASCII),
                    "update-ref", "--stdin");
            if (result.exit() != 0) throw new IOException("Target ref transaction failed: " + result.err().strip());
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("Interrupted during target ref transaction", e);
        }
    }
}
