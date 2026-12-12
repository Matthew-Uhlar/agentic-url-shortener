package dev.shortener.workflow;

import java.nio.file.Files;
import java.nio.file.Path;

/** Test-only delays, active only with WORKFLOW_TEST_HOOKS=enabled and a marker file in the workflow home. */
final class TestHooks {
    private TestHooks() {}

    static boolean enabled() {
        return "enabled".equals(System.getenv("WORKFLOW_TEST_HOOKS"));
    }

    /** Sleeps for the seconds written in {@code <home>/<marker>}, if present (test hooks only). */
    static void pauseAt(Path home, String marker) {
        Path file = home.resolve(marker);
        if (!enabled() || !Files.isRegularFile(file)) {
            return;
        }
        try {
            Thread.sleep((long) (Double.parseDouble(Files.readString(file).strip()) * 1000));
        } catch (java.io.IOException | InterruptedException e) {
            throw new IllegalStateException("test hook " + marker, e);
        }
    }

    /** Sleeps for the seconds written in {@code <home>/<marker>}, if present. */
    static void pause(TaskContext ctx, String marker) throws Exception {
        Path home = ctx.workDir();
        while (home != null && !home.getFileName().toString().equals("runs")) {
            home = home.getParent();
        }
        if (!enabled() || home == null) {
            return;
        }
        Path file = home.getParent().resolve(marker);
        if (Files.isRegularFile(file)) {
            Thread.sleep((long) (Double.parseDouble(Files.readString(file).strip()) * 1000));
        }
    }
}
