package dev.shortener.workflow;

import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.regex.Pattern;

/** Whole-request replay grammar. Keep in sync with tools/engineering-workspace/intake.py. */
final class RequirementIntake {
    private static final String UNIQUE = "unique (?:short(?:ened)? )?(?:links|urls)";
    private static final String LINKS = "(?:our |the )?(?:existing )?(?:short(?:ened)? )?links";
    private static final Pattern GREEN = Pattern.compile(
            "(?:build|create|implement) a (?:url[- ]shortening service|url shortener) that "
            + "(?:accepts valid https urls,? and (?:generates|creates) " + UNIQUE
            + "|(?:generates|creates) " + UNIQUE + " (?:from|for) valid https urls"
            + "|(?:turns|converts) valid https urls into " + UNIQUE + ")");
    private static final Pattern BROWN = Pattern.compile(
            "(?:(?:add|implement) click (?:analytics|tracking) (?:to|for)|track clicks (?:on|for)) "
            + "(?:our |the )?existing short(?:ened)? links,? "
            + "(?:without (?:breaking|changing|disrupting) redirects"
            + "|while (?:preserving redirects|keeping redirects working))");
    private static final Pattern SAFE_LINKS = Pattern.compile(
            "(?:make " + LINKS + " safer(?: for visitors)?|improve (?:the )?safety of " + LINKS
            + "|improve (?:our |the )?(?:existing )?short(?:ened)?[- ]link safety)");

    private RequirementIntake() {}

    static String normalize(String request, String scenario) {
        if (request == null || request.length() > 160 || request.chars().anyMatch(c -> c < 32 || c > 126)) {
            throw new IllegalArgumentException("unsupported replay request");
        }
        String value = request.strip().toLowerCase(Locale.ROOT).replaceAll(" +", " ")
                .replaceFirst("[.!?]+$", "").stripTrailing()
                .replaceFirst("^(?:(?:can|could|would) you )?(?:please,? )?", "")
                .replaceFirst(",? please$", "");
        boolean supported = switch (scenario) {
            case "greenfield-shortener-core" -> GREEN.matcher(value).matches();
            case "brownfield-click-analytics" -> BROWN.matcher(value).matches();
            case "ambiguous-safer-links" -> SAFE_LINKS.matcher(value).matches();
            default -> false;
        };
        if (!supported) throw new IllegalArgumentException("unsupported request: use a documented replay scope");
        return scenario;
    }

    static String sha(String request) {
        return Digests.sha256(request.getBytes(StandardCharsets.UTF_8));
    }
}
