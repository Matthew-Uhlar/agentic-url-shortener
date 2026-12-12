package dev.shortener.workflow;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.TimeUnit;

/**
 * Child processes with output sent to files (so a chatty child can never block on a
 * full pipe), a real wall-clock limit, and a kill that takes the whole process tree.
 */
final class Processes {
    private Processes() {}

    record Result(boolean timedOut, int exit, byte[] stdout, byte[] stderr) {}

    static Result run(List<String> cmd, Path dir, Map<String, String> env, byte[] stdin, Duration limit,
                      Path stdoutFile, Path pidFile) throws IOException, InterruptedException {
        Path out = stdoutFile != null ? stdoutFile : Files.createTempFile("wf-out-", ".txt");
        Path err = Files.createTempFile("wf-err-", ".txt");
        try {
            ProcessBuilder pb = new ProcessBuilder(cmd).directory(dir.toFile())
                    .redirectOutput(out.toFile()).redirectError(err.toFile());
            pb.environment().clear();
            pb.environment().putAll(env);
            if (stdin == null) {
                pb.redirectInput(ProcessBuilder.Redirect.from(new java.io.File("/dev/null")));
            }
            Process p = pb.start();
            if (pidFile != null) {
                Files.writeString(pidFile, Long.toString(p.pid()));
            }
            if (stdin != null) {
                try (var in = p.getOutputStream()) {
                    in.write(stdin);
                }
            }
            if (!p.waitFor(limit.toMillis(), TimeUnit.MILLISECONDS)) {
                killTree(p.toHandle());
                return new Result(true, -1, read(out), read(err));
            }
            return new Result(false, p.exitValue(), read(out), read(err));
        } finally {
            if (stdoutFile == null) {
                Files.deleteIfExists(out);
            }
            Files.deleteIfExists(err);
        }
    }

    /**
     * Kills a process left behind by a runner that died, if the pid still names a live
     * process whose command line contains {@code marker} (guards against pid reuse).
     */
    static boolean killOrphan(Path pidFile, String marker) throws IOException {
        if (!Files.isRegularFile(pidFile)) {
            return false;
        }
        long pid = Long.parseLong(Files.readString(pidFile).strip());
        Optional<ProcessHandle> handle = ProcessHandle.of(pid);
        if (handle.isEmpty() || !handle.get().isAlive()) {
            return false;
        }
        Path cmdline = Path.of("/proc", Long.toString(pid), "cmdline");
        String line = Files.isReadable(cmdline) ? new String(Files.readAllBytes(cmdline), StandardCharsets.UTF_8) : "";
        if (!line.contains(marker)) {
            return false;
        }
        killTree(handle.get());
        return true;
    }

    static void killTree(ProcessHandle root) {
        root.descendants().forEach(ProcessHandle::destroyForcibly);
        root.destroyForcibly();
        try {
            root.onExit().get(10, TimeUnit.SECONDS);
        } catch (Exception ignored) {
            // best effort; the caller reports the step as blocked either way
        }
    }

    private static byte[] read(Path file) throws IOException {
        return Files.exists(file) ? Files.readAllBytes(file) : new byte[0];
    }

    /** Deletes a directory tree without following symbolic links. */
    static void deleteTree(Path root) throws IOException {
        if (!java.nio.file.Files.exists(root, java.nio.file.LinkOption.NOFOLLOW_LINKS)) {
            return;
        }
        try (var walk = java.nio.file.Files.walk(root)) {
            for (Path p : walk.sorted(java.util.Comparator.reverseOrder()).toList()) {
                java.nio.file.Files.delete(p);
            }
        }
    }
}
