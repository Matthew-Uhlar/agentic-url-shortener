package dev.shortener.workflow;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.nio.charset.StandardCharsets;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.Signature;
import java.util.Base64;
import java.util.HexFormat;
import java.util.UUID;
import org.junit.jupiter.api.Test;

/** Disposable keys and synthetic rows exercise the verifier without a running worker. */
class SourceReviewTest {
    private final UUID id = UUID.randomUUID();

    private static String publicHex(KeyPair keys) {
        byte[] der = keys.getPublic().getEncoded();
        return HexFormat.of().formatHex(der, der.length - 32, der.length);
    }

    private RunRecord example(KeyPair technical, KeyPair owner, int revision, boolean demo) {
        var spec = RunStore.JSON.createObjectNode().put("id", "source-change");
        spec.putObject("proposal").put("origin", "operator-model")
                .put("technicalKey", publicHex(technical)).put("ownerKey", publicHex(owner))
                .put("briefSha256", "a".repeat(64)).put("planSha256", "b".repeat(64));
        return new RunRecord(id, "source-change", "Sample change", "c".repeat(64), null, "demo",
                State.AWAITING_TECHNICAL_REVIEW, 1, "d".repeat(64), "e".repeat(64), "f".repeat(64),
                "0".repeat(40), "1".repeat(40), null, null, demo, revision, false,
                null, null, null, spec.toString(), null);
    }

    private static String sign(RunRecord run, KeyPair key) throws Exception {
        Signature s = Signature.getInstance("Ed25519");
        s.initSign(key.getPrivate());
        s.update(SourceReview.message(run, "TECHNICAL", "codex", "APPROVE").getBytes(StandardCharsets.UTF_8));
        return SourceReview.PREFIX + Base64.getEncoder().encodeToString(s.sign());
    }

    @Test
    void signatureIsSpecificToTheActorRoleDecisionAndRevision() throws Exception {
        var gen = KeyPairGenerator.getInstance("Ed25519");
        var tech = gen.generateKeyPair();
        var owner = gen.generateKeyPair();
        var run = example(tech, owner, 1, true);
        String signature = sign(run, tech);
        assertTrue(SourceReview.required(run.spec()));
        assertTrue(SourceReview.valid(run, "TECHNICAL", "codex", "APPROVE", signature));
        assertFalse(SourceReview.valid(run, "TECHNICAL", "other", "APPROVE", signature));
        assertFalse(SourceReview.valid(run, "TECHNICAL", "codex", "REJECT", signature));
        assertFalse(SourceReview.valid(run, "OWNER", "owner", "APPROVE", signature));
        assertFalse(SourceReview.valid(example(tech, owner, 2, true), "TECHNICAL", "codex", "APPROVE", signature));
    }

    @Test
    void rejectsSharedKeysMalformedProofsAndUseOutsideDemoMode() throws Exception {
        var gen = KeyPairGenerator.getInstance("Ed25519");
        var tech = gen.generateKeyPair();
        var owner = gen.generateKeyPair();
        var run = example(tech, owner, 1, true);
        String signature = sign(run, tech);
        assertFalse(SourceReview.valid(example(tech, tech, 1, true), "TECHNICAL", "codex", "APPROVE", signature));
        assertFalse(SourceReview.valid(example(tech, owner, 1, false), "TECHNICAL", "codex", "APPROVE", signature));
        assertFalse(SourceReview.valid(run, "TECHNICAL", "codex", "APPROVE", sign(run, owner)));
        assertFalse(SourceReview.valid(run, "TECHNICAL", "codex", "APPROVE", "typed-demo"));
        assertFalse(SourceReview.valid(run, "TECHNICAL", "codex", "APPROVE", SourceReview.PREFIX + "!"));
    }
}
