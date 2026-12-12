package dev.shortener.app.link;

import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.content;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import java.time.Instant;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.MediaType;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.web.servlet.MockMvc;

import dev.shortener.app.code.CodeGenerator;
import dev.shortener.app.web.IntegrationTest;

/** The database unique constraint drives the retry loop; exhausting it yields a 503 problem. */
@IntegrationTest
class CodeCollisionIntegrationTest {

    private static final String TAKEN = "TakenCd";

    @MockitoBean
    CodeGenerator codes;

    @Autowired
    LinkRepository repository;

    @Autowired
    MockMvc mvc;

    @Test
    void exhaustedRetriesReturn503() throws Exception {
        if (repository.findByCode(TAKEN).isEmpty()) {
            repository.insert(TAKEN, "https://example.com/taken", Instant.now());
        }
        when(codes.next()).thenReturn(TAKEN);

        mvc.perform(post("/api/links").contentType(MediaType.APPLICATION_JSON)
                        .content("{\"url\":\"https://example.com/new\"}"))
                .andExpect(status().isServiceUnavailable())
                .andExpect(content().contentTypeCompatibleWith("application/problem+json"))
                .andExpect(jsonPath("$.code").value("code_space_exhausted"));
    }

    @Test
    void collisionThenFreeCodeSucceeds() throws Exception {
        if (repository.findByCode(TAKEN).isEmpty()) {
            repository.insert(TAKEN, "https://example.com/taken", Instant.now());
        }
        when(codes.next()).thenReturn(TAKEN, TAKEN, "FreeCd" + (char) ('a' + (int) (System.nanoTime() % 26)));

        mvc.perform(post("/api/links").contentType(MediaType.APPLICATION_JSON)
                        .content("{\"url\":\"https://example.com/new\"}"))
                .andExpect(status().isCreated());
    }
}
