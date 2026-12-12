package dev.shortener.workflow;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/** Runs git with a fixed, minimal environment: no user config, no hooks, no credential helpers. */
final class Git {
    static final String EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904";

    private Git() {}

    record Result(int exit, String out, String err) {
        String line() {
            return out.strip();
        }
    }

    static Result run(Path dir, Map<String, String> extraEnv, byte[] stdin, String... args) throws IOException, InterruptedException {
        List<String> cmd = new ArrayList<>(List.of("git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
                "-c", "core.autocrlf=false", "-c", "core.symlinks=false"));
        cmd.addAll(List.of(args));
        Map<String, String> env = new java.util.HashMap<>();
        env.put("PATH", "/usr/bin:/bin");
        env.put("HOME", dir.toString());
        env.put("GIT_CONFIG_NOSYSTEM", "1");
        env.put("GIT_CONFIG_GLOBAL", "/dev/null");
        env.put("GIT_TERMINAL_PROMPT", "0");
        env.put("LC_ALL", "C");
        env.putAll(extraEnv);
        Processes.Result r = Processes.run(cmd, dir, env, stdin, java.time.Duration.ofSeconds(60), null, null);
        if (r.timedOut()) {
            throw new IOException("git timed out: " + String.join(" ", args));
        }
        return new Result(r.exit(), new String(r.stdout(), StandardCharsets.UTF_8), new String(r.stderr(), StandardCharsets.UTF_8));
    }

    static String must(Path dir, Map<String, String> env, String... args) throws IOException, InterruptedException {
        Result r = run(dir, env, null, args);
        if (r.exit() != 0) {
            throw new IOException("git " + String.join(" ", args) + " failed: " + r.err().strip());
        }
        return r.line();
    }

    /** {@link #must} for use inside a callback that cannot throw checked exceptions. */
    static String mustUnchecked(Path dir, String... args) {
        try {
            return must(dir, Map.of(), args);
        } catch (IOException e) {
            throw new java.io.UncheckedIOException(e);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("interrupted during git " + args[0], e);
        }
    }

    static String must(Path dir, String... args) throws IOException, InterruptedException {
        return must(dir, Map.of(), args);
    }

    /** Fixed author, committer and dates, so the same inputs always give the same commit id. */
    static Map<String, String> identity(String name, String email, String isoDate) {
        return Map.of("GIT_AUTHOR_NAME", name, "GIT_AUTHOR_EMAIL", email, "GIT_AUTHOR_DATE", isoDate,
                "GIT_COMMITTER_NAME", name, "GIT_COMMITTER_EMAIL", email, "GIT_COMMITTER_DATE", isoDate);
    }

    /** Raw bytes of a blob ({@code <commit>:<path>}), or null if it does not exist. */
    static byte[] blob(Path repo, String spec) throws IOException, InterruptedException {
        List<String> cmd = List.of("git", "cat-file", "blob", spec);
        Map<String, String> env = Map.of("PATH", "/usr/bin:/bin", "HOME", repo.toString(), "GIT_CONFIG_NOSYSTEM", "1",
                "GIT_CONFIG_GLOBAL", "/dev/null", "LC_ALL", "C");
        Processes.Result r = Processes.run(cmd, repo, env, null, java.time.Duration.ofSeconds(60), null, null);
        return r.timedOut() || r.exit() != 0 ? null : r.stdout();
    }

    /**
     * The contract library's baseline manifest digest computed from a commit: one line
     * "mode kind sha256\tpath\n" per entry, sorted by path, where a file is 100644 or 100755 and a
     * symlink is 120000 hashed over its target (scenarios/contract-lib/admission.py manifest_digest).
     * Null when the tree holds anything else (a submodule).
     */
    static String manifestDigest(Path repo, String commit) throws IOException, InterruptedException {
        String listing = must(repo, "ls-tree", "-r", "-z", "--full-tree", commit);
        java.util.TreeMap<String, String> lines = new java.util.TreeMap<>();
        for (String entry : listing.split("\0")) {
            if (entry.isEmpty()) {
                continue;
            }
            int tab = entry.indexOf('\t');
            String[] meta = entry.substring(0, tab).split(" ");
            String path = entry.substring(tab + 1);
            byte[] blob = blob(repo, meta[2]);
            if (blob == null) {
                return null;
            }
            String kind = switch (meta[0]) {
                case "100644", "100755" -> "file";
                case "120000" -> "link";
                default -> null;
            };
            if (kind == null) {
                return null;
            }
            lines.put(path, meta[0] + " " + kind + " " + Digests.sha256(blob) + "\t" + path + "\n");
        }
        return Digests.sha256(String.join("", lines.values()).getBytes(java.nio.charset.StandardCharsets.UTF_8));
    }
}
