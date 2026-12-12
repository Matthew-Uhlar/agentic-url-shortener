package dev.shortener.workflow;

import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.KeyFactory;
import java.security.Signature;
import java.security.spec.X509EncodedKeySpec;
import java.util.Base64;

/** Additional proof of key possession for operator-generated isolated candidates. */
final class SourceReview {
    static final String PREFIX = "signed-demo-v1:";

    private SourceReview() {}

    static boolean required(Scenario scenario) {
        return "labeled-links".equals(scenario.id()) || "operator-model".equals(scenario.sourceDigest("origin"));
    }

    static String message(RunRecord run, String role, String actor, String decision) {
        return String.join("\n", "shortener-isolated-review-v1", run.id().toString(), run.scenario(),
                role, actor, decision, Integer.toString(run.planRevision()),
                run.spec().sourceDigest("briefSha256"), run.spec().sourceDigest("planSha256"),
                run.requirementSha256(), run.patchSha256(), run.candidateSha256(),
                run.evidenceSha256(), run.candidateCommit()) + "\n";
    }

    static boolean valid(RunRecord run, String role, String actor, String decision, String proof) {
        if (!run.demoMode() || proof == null || !proof.startsWith(PREFIX)) return false;
        Scenario scenario = run.spec();
        String tech = scenario.sourceDigest("technicalKey");
        String owner = scenario.sourceDigest("ownerKey");
        if (tech.equals(owner) || !tech.matches("[0-9a-f]{64}") || !owner.matches("[0-9a-f]{64}")) return false;
        if (!role.equals("TECHNICAL") && !role.equals("OWNER")) return false;
        try {
            String key = role.equals("TECHNICAL") ? tech : owner;
            // RFC 8410 Ed25519 SubjectPublicKeyInfo with exactly one raw 32-byte key.
            byte[] der = java.util.HexFormat.of().parseHex("302a300506032b6570032100" + key);
            Signature checker = Signature.getInstance("Ed25519");
            checker.initVerify(KeyFactory.getInstance("Ed25519").generatePublic(new X509EncodedKeySpec(der)));
            checker.update(message(run, role, actor, decision).getBytes(StandardCharsets.UTF_8));
            return checker.verify(Base64.getDecoder().decode(proof.substring(PREFIX.length())));
        } catch (IllegalArgumentException | GeneralSecurityException invalid) {
            return false;
        }
    }
}
