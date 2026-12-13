package dev.shortener.reviewer;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.mockito.Mockito.clearInvocations;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.content;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import dev.shortener.app.ShortenerApplication;
import dev.shortener.app.code.CodeGenerator;
import dev.shortener.app.link.DestinationUrlValidator;
import java.util.List;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc;
import org.springframework.http.MediaType;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.context.bean.override.mockito.MockitoSpyBean;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.ResultActions;

/** Separate reviewer exercise. Requests go through Spring MVC in process against disposable PostgreSQL. */
@SpringBootTest(classes = ShortenerApplication.class)
@AutoConfigureMockMvc
@ActiveProfiles("test")
class ReviewerHostnamePreviewTest {
    private static final String CREATE = "/api/links";
    private static final String VALIDATE = CREATE + "/preview";
    private static final String DESTINATION = "https://example.invalid/guide?q=2#part";

    @Autowired MockMvc mvc;
    @Autowired JdbcClient database;
    @MockitoBean CodeGenerator codes;
    @MockitoSpyBean DestinationUrlValidator validator;

    private static String body(String url) {
        return "{\"url\":\"" + url + "\"}";
    }

    private long links() {
        return database.sql("select count(*) from links").query(Long.class).single();
    }

    private ResultActions request(String path, String json) throws Exception {
        return mvc.perform(post(path).contentType(MediaType.APPLICATION_JSON).content(json));
    }

    private void accepted(String json, String host, boolean https) throws Exception {
        long before = links();
        String expected = "{\"hostname\":\"" + host + "\",\"https\":" + https + "}";
        request(VALIDATE, json).andExpect(status().isOk())
                .andExpect(content().contentTypeCompatibleWith(MediaType.APPLICATION_JSON))
                .andExpect(content().json(expected, org.springframework.test.json.JsonCompareMode.STRICT))
                .andExpect(header().doesNotExist("Location"));
        verify(codes, never()).next();
        assertEquals(before, links(), "Preview persisted a link");
    }

    private void rejected(String json, int expected, String problem) throws Exception {
        long before = links();
        for (String path : List.of(VALIDATE, CREATE)) {
            String response = request(path, json).andExpect(status().is(expected))
                    .andExpect(content().contentTypeCompatibleWith(MediaType.APPLICATION_PROBLEM_JSON))
                    .andExpect(jsonPath("$.status").value(expected))
                    .andExpect(jsonPath("$.title").isNotEmpty())
                    .andExpect(jsonPath("$.code").value(problem))
                    .andExpect(header().doesNotExist("Location"))
                    .andReturn().getResponse().getContentAsString();
            assertFalse(response.contains("preview-no-echo"), "Error response echoed the destination");
            assertEquals(before, links(), "Invalid request persisted a link");
            verify(codes, never()).next();
        }
    }

    @Test
    void acceptsHttpAndHttpsWithoutCreatingLinks() throws Exception {
        accepted(body(DESTINATION), "example.invalid", true);
        accepted(body("http://example.invalid/"), "example.invalid", false);
        accepted("{\"url\":\"HTTPS://Example.invalid/\",\"extra\":true}", "Example.invalid", true);
    }

    @Test
    void schemeControlsTheFlagAndOnlyTheParsedHostIsReturned() throws Exception {
        accepted(body("hTtp://reader@Example.invalid:443/https?https=true#https"), "Example.invalid", false);
        accepted(body("HttPs://[2001:DB8::7]:80/test?token=fake#part"), "[2001:DB8::7]", true);
        accepted(body("https://example.invalid@Actual.invalid:80/hidden"), "Actual.invalid", true);
    }

    @Test
    void unparseableHostDoesNotLeakTheInputOrStoreAnything() throws Exception {
        long before = links();
        String result = request(VALIDATE, body("https://bad_host.invalid/preview-no-echo"))
                .andExpect(status().isBadRequest()).andExpect(jsonPath("$.code").value("invalid_url"))
                .andExpect(header().doesNotExist("Location"))
                .andReturn().getResponse().getContentAsString();
        assertFalse(result.contains("preview-no-echo"));
        assertFalse(result.contains("bad_host.invalid"));
        assertEquals(before, links());
        verify(codes, never()).next();
    }

    @Test
    void rejectsMissingAndInvalidDestinationsLikeCreation() throws Exception {
        for (String invalid : List.of("{}", "{\"url\":null}", "{\"url\":42}", "{\"url\":[]}",
                body(""), body("relative"), body("ftp://example.invalid/preview-no-echo"),
                body("https:///no-host"), body("https://example.invalid/a b"))) {
            rejected(invalid, 400, "invalid_url");
        }
    }

    @Test
    void distinguishesInvalidJsonFromInvalidDestinations() throws Exception {
        for (String malformed : List.of("", "{", "[]", "null", "\"https://example.invalid\"",
                body("https://example.invalid/preview-no-echo") + " trailing")) {
            rejected(malformed, 400, "malformed_request");
        }
    }

    @Test
    void preservesTheUrlLengthBoundary() throws Exception {
        String base = "https://example.invalid/";
        String limit = base + "x".repeat(2048 - base.length());
        accepted(body(limit), "example.invalid", true);
        rejected(body(limit + "x"), 400, "invalid_url");
    }

    @Test
    void preservesTheRequestByteLimit() throws Exception {
        String json = body("https://example.invalid/preview-no-echo");
        String limit = json + " ".repeat(16384 - json.length());
        accepted(limit, "example.invalid", true);
        rejected(limit + " ", 413, "request_too_large");
    }

    @Test
    void unexpectedValidatorFailureIsSanitized() throws Exception {
        String url = "https://example.invalid/preview-no-echo";
        doThrow(new IllegalStateException(url)).when(validator).validate(url);
        rejected(body(url), 500, "internal_error");
    }

    @Test
    void onlyExplicitCreationAllocatesACodeAndExistingRedirectsRemainIntact() throws Exception {
        long before = links();
        String code = "RvPrv72";
        when(codes.next()).thenReturn(code);
        accepted(body(DESTINATION), "example.invalid", true);
        request(CREATE, body(DESTINATION)).andExpect(status().isCreated())
                .andExpect(header().string("Location", CREATE + "/" + code))
                .andExpect(jsonPath("$.code").value(code));
        verify(codes, times(1)).next();
        assertEquals(before + 1, links());
        clearInvocations(codes);
        accepted(body(DESTINATION), "example.invalid", true);
        rejected(body("/relative"), 400, "invalid_url");
        mvc.perform(get(CREATE + "/" + code)).andExpect(status().isOk())
                .andExpect(jsonPath("$.url").value(DESTINATION));
        mvc.perform(get("/" + code)).andExpect(status().isFound())
                .andExpect(header().string("Location", DESTINATION));
        assertEquals(before + 1, links());
    }
}
