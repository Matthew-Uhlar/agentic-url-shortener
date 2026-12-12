package dev.shortener.app.web;

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.content;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.MediaType;
import org.springframework.test.json.JsonCompareMode;
import org.springframework.test.web.servlet.MockMvc;

import tools.jackson.databind.json.JsonMapper;

@IntegrationTest
class RedirectIntegrationTest {

    @Autowired
    MockMvc mvc;

    @Autowired
    JsonMapper json;

    @Test
    void redirectsWith302LocationAndNoStore() throws Exception {
        String url = "https://example.com/landing?utm=x&y=%20z";
        String code = createCode(url);
        mvc.perform(get("/" + code))
                .andExpect(status().isFound())
                .andExpect(header().string("Location", url))
                .andExpect(header().string("Cache-Control", "no-store"));
    }

    @Test
    void codesAreCaseSensitive() throws Exception {
        String code = createCode("https://example.com/case");
        String flipped = flipCase(code);
        if (!flipped.equals(code)) {
            mvc.perform(get("/" + flipped)).andExpect(status().isNotFound());
        }
    }

    @Test
    void unknownCodeIs404Problem() throws Exception {
        mvc.perform(get("/Zz9Zz9Z"))
                .andExpect(status().isNotFound())
                .andExpect(content().contentTypeCompatibleWith("application/problem+json"))
                .andExpect(jsonPath("$.status").value(404))
                .andExpect(jsonPath("$.title").isNotEmpty());
    }

    @ParameterizedTest
    @ValueSource(strings = {"/api", "/abc", "/abcdefgh", "/abc-def", "/api/", "/favicon.ico", "/"})
    void reservedAndMalformedPathsAreNotFound(String path) throws Exception {
        mvc.perform(get(path)).andExpect(status().isNotFound());
    }

    @ParameterizedTest
    @ValueSource(strings = {"/api", "/actuator", "/api/links", "/actuator/health"})
    void reservedSegmentsNeverRedirect(String path) throws Exception {
        mvc.perform(get(path)).andExpect(result ->
                org.assertj.core.api.Assertions.assertThat(result.getResponse().getStatus())
                        .as("status for %s", path).isNotIn(301, 302, 303, 307, 308));
    }

    @Test
    void healthIsUpWithStatusOnly() throws Exception {
        mvc.perform(get("/actuator/health"))
                .andExpect(status().isOk())
                .andExpect(content().json("{\"status\":\"UP\"}", JsonCompareMode.STRICT));
    }

    private String createCode(String url) throws Exception {
        String body = mvc.perform(post("/api/links").contentType(MediaType.APPLICATION_JSON)
                        .content(json.writeValueAsString(java.util.Map.of("url", url))))
                .andExpect(status().isCreated())
                .andReturn().getResponse().getContentAsString();
        return json.readTree(body).get("code").stringValue();
    }

    private static String flipCase(String code) {
        StringBuilder flipped = new StringBuilder();
        for (char c : code.toCharArray()) {
            flipped.append(Character.isUpperCase(c) ? Character.toLowerCase(c) : Character.toUpperCase(c));
        }
        return flipped.toString();
    }
}
