package dev.shortener.app.web;

import static org.assertj.core.api.Assertions.assertThat;
import static org.hamcrest.Matchers.matchesPattern;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.content;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import java.time.Instant;
import java.util.stream.Stream;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.Arguments;
import org.junit.jupiter.params.provider.MethodSource;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.MvcResult;

import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

@IntegrationTest
class LinkApiIntegrationTest {

    private static final String PROBLEM_JSON = "application/problem+json";

    @Autowired
    MockMvc mvc;

    @Autowired
    JsonMapper json;

    @Test
    void createReturns201WithLocationAndBody() throws Exception {
        MvcResult result = mvc.perform(post("/api/links")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"url\":\"https://example.com/path?q=1#frag\"}"))
                .andExpect(status().isCreated())
                .andExpect(content().contentTypeCompatibleWith(MediaType.APPLICATION_JSON))
                .andExpect(jsonPath("$.code").value(matchesPattern("[0-9A-Za-z]{7}")))
                .andExpect(jsonPath("$.url").value("https://example.com/path?q=1#frag"))
                .andReturn();
        JsonNode body = json.readTree(result.getResponse().getContentAsString());
        String code = body.get("code").stringValue();
        assertThat(result.getResponse().getHeader("Location")).isEqualTo("/api/links/" + code);
        assertThat(body.get("shortUrl").stringValue()).isEqualTo("https://sho.rt/" + code);
        Instant createdAt = Instant.parse(body.get("createdAt").stringValue());
        assertThat(body.get("createdAt").stringValue()).endsWith("Z");
        assertThat(createdAt).isBetween(Instant.now().minusSeconds(60), Instant.now().plusSeconds(1));
    }

    @Test
    void getReturnsTheSameBodyAsCreate() throws Exception {
        String created = create("https://example.com/get");
        String code = json.readTree(created).get("code").stringValue();
        mvc.perform(get("/api/links/" + code))
                .andExpect(status().isOk())
                .andExpect(content().json(created, org.springframework.test.json.JsonCompareMode.STRICT));
    }

    @Test
    void sameUrlTwiceGivesTwoCodes() throws Exception {
        String first = json.readTree(create("https://example.com/dup")).get("code").stringValue();
        String second = json.readTree(create("https://example.com/dup")).get("code").stringValue();
        assertThat(first).isNotEqualTo(second);
    }

    @Test
    void acceptsUrlOfExactlyMaximumLength() throws Exception {
        String prefix = "https://example.com/";
        String url = prefix + "a".repeat(2048 - prefix.length());
        mvc.perform(post("/api/links").contentType(MediaType.APPLICATION_JSON)
                        .content("{\"url\":\"" + url + "\"}"))
                .andExpect(status().isCreated())
                .andExpect(jsonPath("$.url").value(url));
    }

    @Test
    void acceptsUppercaseSchemeAndExtraFields() throws Exception {
        mvc.perform(post("/api/links").contentType(MediaType.APPLICATION_JSON)
                        .content("{\"url\":\"HTTPS://Example.com/\",\"note\":\"ignored\"}"))
                .andExpect(status().isCreated());
    }

    static Stream<Arguments> invalidUrlBodies() {
        String tooLong = "https://example.com/" + "a".repeat(2048 - 19);
        return Stream.of(
                Arguments.of("{}"),
                Arguments.of("{\"url\":null}"),
                Arguments.of("{\"url\":\"\"}"),
                Arguments.of("{\"url\":42}"),
                Arguments.of("{\"url\":[\"https://example.com\"]}"),
                Arguments.of("{\"url\":\"example.com\"}"),
                Arguments.of("{\"url\":\"/relative/path\"}"),
                Arguments.of("{\"url\":\"//example.com/x\"}"),
                Arguments.of("{\"url\":\"ftp://example.com/file\"}"),
                Arguments.of("{\"url\":\"javascript:alert(1)\"}"),
                Arguments.of("{\"url\":\"mailto:a@example.com\"}"),
                Arguments.of("{\"url\":\"data:text/html,hi\"}"),
                Arguments.of("{\"url\":\"http://\"}"),
                Arguments.of("{\"url\":\"https:///path-only\"}"),
                Arguments.of("{\"url\":\"http://exa mple.com/\"}"),
                Arguments.of("{\"url\":\" https://example.com/\"}"),
                Arguments.of("{\"url\":\"" + tooLong + "\"}"));
    }

    @ParameterizedTest
    @MethodSource("invalidUrlBodies")
    void rejectsInvalidUrls(String body) throws Exception {
        mvc.perform(post("/api/links").contentType(MediaType.APPLICATION_JSON).content(body))
                .andExpect(status().isBadRequest())
                .andExpect(content().contentTypeCompatibleWith(PROBLEM_JSON))
                .andExpect(jsonPath("$.status").value(400))
                .andExpect(jsonPath("$.title").isNotEmpty())
                .andExpect(jsonPath("$.code").value("invalid_url"));
    }

    @ParameterizedTest
    @ValueSource(strings = {"not json", "", "{", "[]", "\"https://example.com\"", "null", "{\"url\":\"x\"} trailing"})
    void rejectsBodiesThatAreNotAJsonObject(String body) throws Exception {
        mvc.perform(post("/api/links").contentType(MediaType.APPLICATION_JSON).content(body))
                .andExpect(status().isBadRequest())
                .andExpect(content().contentTypeCompatibleWith(PROBLEM_JSON))
                .andExpect(jsonPath("$.code").value("malformed_request"));
    }

    @Test
    void nonJsonContentTypeIsMalformed() throws Exception {
        mvc.perform(post("/api/links").contentType(MediaType.TEXT_PLAIN).content("url=https://example.com"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.code").value("malformed_request"));
    }

    @Test
    void rejectsOversizedBody() throws Exception {
        String padding = " ".repeat(JsonBodyReader.MAX_BODY_BYTES);
        mvc.perform(post("/api/links").contentType(MediaType.APPLICATION_JSON)
                        .content("{\"url\":\"https://example.com/\"}" + padding))
                .andExpect(status().isContentTooLarge())
                .andExpect(content().contentTypeCompatibleWith(PROBLEM_JSON))
                .andExpect(jsonPath("$.code").value("request_too_large"));
    }

    @Test
    void getUnknownCodeIs404Problem() throws Exception {
        mvc.perform(get("/api/links/Unknown"))
                .andExpect(status().isNotFound())
                .andExpect(content().contentTypeCompatibleWith(PROBLEM_JSON))
                .andExpect(jsonPath("$.status").value(404))
                .andExpect(jsonPath("$.title").isNotEmpty());
    }

    @ParameterizedTest
    @ValueSource(strings = {"short", "toolong12", "bad-cod", "bad_cod"})
    void getMalformedCodeIs404(String code) throws Exception {
        mvc.perform(get("/api/links/" + code))
                .andExpect(status().isNotFound())
                .andExpect(content().contentTypeCompatibleWith(PROBLEM_JSON));
    }

    private String create(String url) throws Exception {
        return mvc.perform(post("/api/links").contentType(MediaType.APPLICATION_JSON)
                        .content(json.writeValueAsString(java.util.Map.of("url", url))))
                .andExpect(status().isCreated())
                .andExpect(header().exists("Location"))
                .andReturn().getResponse().getContentAsString();
    }
}
