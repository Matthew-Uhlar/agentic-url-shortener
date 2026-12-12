package dev.shortener.workflow;

import java.util.Collection;
import java.util.List;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * Path guardrails. A change may touch only the files its scenario names exactly, and
 * never the workflow's own trust base: CI, the verifier and runner, tooling, the
 * workflow engine, scenarios and their contracts, dotfiles or service registrations.
 * Build files are allowed only when a scenario names them exactly.
 */
public final class Policy {
    static final List<String> DENIED_PREFIXES = List.of(".github/", "runner/", "tools/", "workflow/", "scenarios/",
            "docs/evidence/", "docs/reviews/", "orchestrator/", "reviewer/");
    static final Set<String> BUILD_FILES = Set.of("pom.xml", "mvnw", "mvnw.cmd", "build.gradle", "build.gradle.kts",
            "settings.gradle", "settings.gradle.kts", "gradlew", "gradlew.bat", "Makefile", "package.json", "Dockerfile");
    private static final Pattern SAFE = Pattern.compile("^[A-Za-z0-9_][A-Za-z0-9_./-]{0,199}$");

    private Policy() {}

    /** True if the relative path could leave its root. */
    static boolean escapes(String path) {
        return path == null || path.isBlank() || path.startsWith("/") || path.contains("\\")
                || List.of(path.split("/")).contains("..");
    }

    /** True for a directory pattern: {@code some/dir/**} covers every file below some/dir. */
    static boolean isPattern(String p) {
        return p.endsWith("/**");
    }

    static String base(String p) {
        return isPattern(p) ? p.substring(0, p.length() - 3) : p;
    }

    /** True if the allowed entry (exact file or directory pattern) covers the path or pattern. */
    static boolean covers(String allowed, String path) {
        if (!isPattern(allowed)) {
            return allowed.equals(path);
        }
        String b = base(allowed) + "/";
        return base(path).startsWith(b) || allowed.equals(path);
    }

    /** True if two target entries could name the same file. */
    static boolean overlaps(String a, String b) {
        return base(a).equals(base(b)) || (isPattern(a) && base(b).startsWith(base(a) + "/"))
                || (isPattern(b) && base(a).startsWith(base(b) + "/"));
    }

    /** Why this target entry (a file or a {@code dir/**} pattern) may not be declared, or null. */
    public static String patternRefusal(String entry, Collection<String> allowed) {
        if (!isPattern(entry)) {
            return refusal(entry, allowed);
        }
        String b = base(entry);
        String why = shape(b);
        if (why != null) {
            return why;
        }
        for (String prefix : DENIED_PREFIXES) {
            if (prefix.startsWith(b + "/")) {
                return "pattern covers the workflow's trust base: " + entry;
            }
        }
        if (b.equals("docs") || allowed.stream().noneMatch(a -> covers(a, entry))) {
            return "not inside the scenario's target paths: " + entry;
        }
        return null;
    }

    private static String shape(String path) {
        if (escapes(path) || !SAFE.matcher(path).matches() || path.contains("//") || path.endsWith("/") || path.contains("*")) {
            return "not a plain relative file path: " + path;
        }
        for (String segment : path.split("/")) {
            if (segment.startsWith(".")) {
                return "dotfiles and dot-directories are never changed: " + path;
            }
        }
        for (String prefix : DENIED_PREFIXES) {
            if ((path + "/").startsWith(prefix)) {
                return "the workflow's trust base is never changed: " + path;
            }
        }
        if (path.startsWith("docs/") && path.indexOf('/', 5) < 0) {
            return "top-level docs (handoffs, checklists) are never changed by a run: " + path;
        }
        if (path.contains("META-INF/services")) {
            return "service registrations are never changed: " + path;
        }
        return null;
    }

    /** Why this file may not be changed, or null when the scenario's target entries allow it. */
    public static String refusal(String path, Collection<String> allowed) {
        String why = shape(path);
        if (why != null) {
            return why;
        }
        boolean build = BUILD_FILES.contains(path.substring(path.lastIndexOf('/') + 1));
        if (build ? !allowed.contains(path) : allowed.stream().noneMatch(a -> covers(a, path))) {
            return (build ? "build file not named exactly by the scenario: " : "not one of the scenario's target paths: ") + path;
        }
        return null;
    }
}
