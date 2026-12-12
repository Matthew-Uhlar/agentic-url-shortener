package dev.shortener.reviewer;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.Mockito.clearInvocations;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.regex.Pattern;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.core.env.Environment;
import org.springframework.test.context.bean.override.mockito.MockitoBean;

import dev.shortener.app.ShortenerApplication;
import dev.shortener.app.code.CodeGenerator;

/**
 * Reviewer-owned (scenarios/contract-lib/reviewer-tests; copied in by the verifier after
 * admission, never written by a candidate). Forces code collisions through the contract's
 * internal seam, a {@link CodeGenerator} bean, and checks over real HTTP that a create
 * retries at most 5 times after the first collision (6 codes drawn) and then answers
 * 503 problem+json with code "code_space_exhausted".
 */
@SpringBootTest(classes = ShortenerApplication.class,
        webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
class ReviewerCodeCollisionTest {

    private static final String TAKEN = "RvwTkn7";
    private static final Pattern EXHAUSTED =
            Pattern.compile("\"code\"\\s*:\\s*\"code_space_exhausted\"");

    @MockitoBean
    CodeGenerator codes;

    @Autowired
    Environment environment;

    private final HttpClient http = HttpClient.newBuilder()
            .connectTimeout(Duration.ofSeconds(5)).build();

    private HttpResponse<String> create(String url) throws Exception {
        String port = environment.getProperty("local.server.port");
        HttpRequest request = HttpRequest.newBuilder(
                        URI.create("http://127.0.0.1:" + port + "/api/links"))
                .timeout(Duration.ofSeconds(20))
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString("{\"url\":\"" + url + "\"}"))
                .build();
        return http.send(request, HttpResponse.BodyHandlers.ofString());
    }

    private void ensureTaken() throws Exception {
        when(codes.next()).thenReturn(TAKEN);
        int status = create("https://example.com/reviewer/taken").statusCode();
        assertTrue(status == 201 || status == 503, "seeding the taken code answered " + status);
        clearInvocations(codes);
    }

    @Test
    void exhaustedRetriesAnswer503() throws Exception {
        ensureTaken();
        when(codes.next()).thenReturn(TAKEN);
        HttpResponse<String> response = create("https://example.com/reviewer/new");
        assertEquals(503, response.statusCode());
        assertTrue(response.headers().firstValue("Content-Type").orElse("")
                .startsWith("application/problem+json"), "503 is not problem+json");
        assertTrue(EXHAUSTED.matcher(response.body()).find(), "no code_space_exhausted");
        verify(codes, times(6)).next();
    }

    @Test
    void collisionThenFreeCodeSucceeds() throws Exception {
        ensureTaken();
        String free = "Rv" + Long.toString(System.nanoTime() % 60466176L, 36);
        free = (free + "00000").substring(0, 7);
        when(codes.next()).thenReturn(TAKEN, TAKEN, free);
        HttpResponse<String> response = create("https://example.com/reviewer/free");
        assertEquals(201, response.statusCode());
        assertTrue(response.body().contains("\"" + free + "\""), "the free code was not used");
        verify(codes, times(3)).next();
    }
}
