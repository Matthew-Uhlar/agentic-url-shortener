package dev.shortener.app.web;

import java.io.IOException;
import java.io.InputStream;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.stereotype.Component;

import tools.jackson.core.JacksonException;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/**
 * Reads a bounded JSON object request body. Reading the body here, rather than through message
 * converters, caps memory use per request and maps every non-JSON body (whatever its declared
 * content type) to one client error.
 */
@Component
public class JsonBodyReader {

    /** Enough for a maximum-length URL even with every character JSON-escaped, plus fields. */
    public static final int MAX_BODY_BYTES = 16 * 1024;

    private final JsonMapper jsonMapper;

    public JsonBodyReader(JsonMapper jsonMapper) {
        this.jsonMapper = jsonMapper;
    }

    /**
     * @throws RequestTooLargeException if the body exceeds {@value #MAX_BODY_BYTES} bytes
     * @throws MalformedRequestException if the body is not a JSON object
     */
    public JsonNode readObject(HttpServletRequest request) throws IOException {
        if (request.getContentLengthLong() > MAX_BODY_BYTES) {
            throw new RequestTooLargeException(MAX_BODY_BYTES);
        }
        byte[] body;
        try (InputStream in = request.getInputStream()) {
            body = in.readNBytes(MAX_BODY_BYTES + 1);
        }
        if (body.length > MAX_BODY_BYTES) {
            throw new RequestTooLargeException(MAX_BODY_BYTES);
        }
        JsonNode node;
        try {
            node = jsonMapper.readTree(body);
        } catch (JacksonException e) {
            throw new MalformedRequestException("request body is not valid JSON");
        }
        if (node == null || !node.isObject()) {
            throw new MalformedRequestException("request body must be a JSON object");
        }
        return node;
    }
}
