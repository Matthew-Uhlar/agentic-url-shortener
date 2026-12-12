package dev.shortener.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * A scenario: the input a run executes (docs/SCENARIO-FORMAT.md). It is parsed and
 * checked once at submission, stored on the run (scenario_spec, immutable), and read
 * back by every task, so editing scenario.json later never changes a running run.
 * Paths inside it are relative to the scenario directory and may not leave it.
 */
public final class Scenario {
    static final Pattern ID = Pattern.compile("^[a-z][a-z0-9-]{0,47}$");
    static final Pattern ANSWER = Pattern.compile("^[a-z0-9][a-z0-9-]{0,31}$");
    private static final Pattern ADD = Pattern.compile(
            "^Add exactly (src/main/java/[A-Za-z0-9_/]+\\.java) as a regular Java source file\\.$", Pattern.MULTILINE);

    private final JsonNode spec;
    private final Path dir;

    private Scenario(JsonNode spec, Path dir) {
        this.spec = spec;
        this.dir = dir;
    }

    /** Reads and validates {@code <dir>/scenario.json}. */
    public static Scenario load(Path dir) throws IOException {
        Path abs = dir.toAbsolutePath().normalize();
        JsonNode node = RunStore.JSON.readTree(Files.readAllBytes(abs.resolve("scenario.json")));
        Scenario s = new Scenario(node, abs);
        s.validate();
        return s;
    }

    /**
     * The V1 command line ({@code submit --requirement --fixture --worker}) as a scenario:
     * one file named by the requirement's "Add exactly ..." line, one replayed proposal,
     * and the verifier trusted for that requirement.
     */
    public static Scenario legacy(String requirementText, Path fixture, String worker) {
        Matcher m = ADD.matcher(requirementText);
        String fixtureId = requirementText.lines().findFirst().orElse("").strip();
        ObjectNode n = RunStore.JSON.createObjectNode();
        n.put("schema", 1);
        n.put("id", fixtureId.replaceAll("[^a-z0-9-]", "-").replaceAll("-v[0-9]+$", ""));
        n.put("kind", "greenfield");
        n.put("worker", worker);
        n.putNull("baseline");
        var paths = n.putArray("targetPaths");
        if (m.find()) {
            paths.add(m.group(1));
        }
        n.putObject("proposal").put("replay", fixture.toAbsolutePath().normalize().toString());
        n.put("verifier", "runner/verify-candidate");
        n.putNull("clarification");
        return new Scenario(n, null);
    }

    public static Scenario fromJson(String json, Path dir) {
        try {
            return new Scenario(RunStore.JSON.readTree(json), dir);
        } catch (IOException e) {
            throw new IllegalStateException("stored scenario is not JSON", e);
        }
    }

    void validate() {
        if (spec.has("schema") && spec.path("schema").asInt() != 1) {
            throw new IllegalArgumentException("scenario schema must be 1");
        }
        if (spec.has("submittedRequest")) {
            RequirementIntake.normalize(spec.path("submittedRequest").textValue(), id());
        }
        if (!ID.matcher(id()).matches()) {
            throw new IllegalArgumentException("scenario id must match " + ID);
        }
        Identity.require(worker(), "scenario worker");
        if (!spec.path("requirement").isTextual()) {
            throw new IllegalArgumentException("scenario needs a requirement file");
        }
        resolve(spec.path("requirement").asText());
        if (targetPaths().isEmpty()) {
            throw new IllegalArgumentException("scenario names no targetPaths");
        }
        for (String p : targetPaths()) {
            String why = Policy.patternRefusal(p, targetPaths());
            if (why != null) {
                throw new IllegalArgumentException("targetPaths: " + why);
            }
        }
        JsonNode proposal = proposal();
        if (!proposal.path("replay").isTextual() && !proposal.path("replayByAnswer").isObject()) {
            throw new IllegalArgumentException("proposal needs replay or replayByAnswer");
        }
        if (proposal.path("replayByAnswer").isObject()) {
            if (answers().isEmpty()) {
                throw new IllegalArgumentException("replayByAnswer needs a clarification with answers");
            }
            for (String a : answers()) {
                if (!proposal.path("replayByAnswer").path(a).isTextual()) {
                    throw new IllegalArgumentException("replayByAnswer has no entry for answer " + a);
                }
                resolve(proposal.path("replayByAnswer").path(a).asText());
            }
        }
        for (String a : answers()) {
            if (!ANSWER.matcher(a).matches()) {
                throw new IllegalArgumentException("clarification answers must match " + ANSWER);
            }
        }
        if (!spec.path("verifier").isTextual()) {
            throw new IllegalArgumentException("scenario needs a verifier");
        }
        if (Policy.escapes(spec.path("verifier").asText())) {
            throw new IllegalArgumentException("verifier path must stay inside the verifier root");
        }
        if (Contracts.profile(spec.path("verifier").asText(), id()) == null) {
            throw new IllegalArgumentException("verifier " + spec.path("verifier").asText() + " is not a pinned entry point"
                    + " (runner/verify-candidate or scenarios/" + id() + "/contract/verify[-name])");
        }
        if (spec.path("smoke").isTextual() && !SmokeTask.PINNED_SMOKE.equals(spec.path("smoke").asText())) {
            throw new IllegalArgumentException("smoke must be the pinned " + SmokeTask.PINNED_SMOKE);
        }
        if (Contracts.profile(spec.path("verifier").asText(), id()) == Contracts.Profile.CONTRACT_LIB_V2
                && !spec.path("smoke").isTextual()) {
            throw new IllegalArgumentException("a service scenario must name the pinned smoke script");
        }
        JsonNode baseline = spec.path("baseline");
        if (baseline.isTextual()) {
            resolve(baseline.asText());
        } else if (baseline.isObject() && !ID.matcher(baseline.path("fromScenario").asText()).matches()) {
            throw new IllegalArgumentException("baseline.fromScenario must name a scenario id");
        }
    }

    /** A path from the scenario, resolved inside its directory (or absolute for a legacy run). */
    public Path resolve(String relative) {
        if (dir == null) {
            Path p = Path.of(relative);
            if (!p.isAbsolute()) {
                throw new IllegalArgumentException("legacy scenario paths are absolute");
            }
            return p.normalize();
        }
        Path p = dir.resolve(relative).normalize();
        if (!p.startsWith(dir) || Path.of(relative).isAbsolute()) {
            throw new IllegalArgumentException("path leaves the scenario directory: " + relative);
        }
        return p;
    }

    /**
     * The proposal source. Scenario directories written by the scenarios thread leave it
     * implicit: a top-level replayByAnswer, or the scenario's own replay/ directory.
     */
    JsonNode proposal() {
        if (spec.path("proposal").isObject()) {
            return spec.path("proposal");
        }
        ObjectNode p = RunStore.JSON.createObjectNode();
        if (spec.path("replayByAnswer").isObject()) {
            p.set("replayByAnswer", spec.path("replayByAnswer"));
        } else if (dir != null && Files.isDirectory(dir.resolve("replay"))) {
            p.put("replay", "replay");
        }
        return p;
    }

    /** The id a proposal and a verifier receipt must name: scenario.json "fixture", else a requirement whose first line is a fixture id, else the scenario id. */
    public String fixtureId(String requirementText) {
        if (spec.path("fixture").isTextual()) {
            return spec.path("fixture").asText();
        }
        String first = requirementText.lines().findFirst().orElse("").strip();
        return dir == null || first.matches("^[a-z0-9][a-z0-9.-]{0,79}$") ? first : id();
    }

    /** Bind a new supported synthetic request in the immutable scenario specification. */
    Scenario withRequest(String request) {
        RequirementIntake.normalize(request, id());
        ObjectNode updated = spec.deepCopy();
        updated.put("submittedRequest", request);
        Scenario scenario = new Scenario(updated, dir);
        scenario.validate();
        return scenario;
    }

    String submittedRequest() {
        return spec.path("submittedRequest").textValue();
    }

    public String requirementText() throws IOException {
        return Files.readString(resolve(spec.path("requirement").asText()), StandardCharsets.UTF_8);
    }

    public String id() {
        return spec.path("id").asText();
    }

    public String kind() {
        return spec.path("kind").asText("greenfield");
    }

    public String worker() {
        return spec.path("worker").asText();
    }

    public Path dir() {
        return dir;
    }

    public List<String> targetPaths() {
        List<String> out = new ArrayList<>();
        spec.path("targetPaths").forEach(n -> out.add(n.asText()));
        return out;
    }

    public List<String> answers() {
        List<String> out = new ArrayList<>();
        spec.path("clarification").path("answers").forEach(n -> out.add(n.asText()));
        spec.path("clarification").path("options").fieldNames().forEachRemaining(out::add);
        return out;
    }

    public boolean hasClarification() {
        return spec.path("clarification").isObject();
    }

    public String question() {
        return spec.path("clarification").path("question").asText("");
    }

    boolean generated() {
        return proposal().path("generated").asBoolean(false);
    }

    String sourceDigest(String field) {
        return proposal().path(field).asText("");
    }

    public boolean live() {
        return proposal().path("live").asBoolean(false);
    }

    /** The replay source (a fixture file or a replay directory) for an answer, or the default one. */
    public Path replaySource(String answer) {
        JsonNode p = proposal();
        if (answer != null && p.path("replayByAnswer").path(answer).isTextual()) {
            return resolve(p.path("replayByAnswer").path(answer).asText());
        }
        if (!p.path("replay").isTextual()) {
            throw new IllegalArgumentException("no replay source for answer " + answer);
        }
        return resolve(p.path("replay").asText());
    }

    /** The replay source used without a clarification answer, or null when every answer has its own. */
    public Path defaultReplay() {
        return proposal().path("replay").isTextual() ? resolve(proposal().path("replay").asText()) : null;
    }

    public String verifier() {
        return spec.path("verifier").asText();
    }

    public String smoke() {
        return spec.path("smoke").isTextual() ? spec.path("smoke").asText() : null;
    }

    /** Baseline directory, or null. */
    public Path baselineDir() {
        return spec.path("baseline").isTextual() ? resolve(spec.path("baseline").asText()) : null;
    }

    /** Scenario whose promoted main is this one's baseline, or null. */
    public String baselineScenario() {
        return spec.path("baseline").path("fromScenario").isTextual() ? spec.path("baseline").path("fromScenario").asText() : null;
    }

    /** Patterns the security task refuses in admitted files: the defaults plus any the scenario adds (never fewer). */
    public List<String> forbiddenApis() {
        List<String> out = new ArrayList<>(SecurityTask.DEFAULT_FORBIDDEN);
        spec.path("security").path("forbidden").forEach(n -> out.add(n.asText()));
        return out;
    }

    public String json() {
        return RunStore.json(spec);
    }

    public Map<String, Object> summary() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("id", id());
        m.put("kind", kind());
        m.put("targetPaths", targetPaths());
        m.put("clarification", hasClarification() ? answers() : null);
        if (submittedRequest() != null) m.put("submittedRequestSha256", RequirementIntake.sha(submittedRequest()));
        return m;
    }
}
