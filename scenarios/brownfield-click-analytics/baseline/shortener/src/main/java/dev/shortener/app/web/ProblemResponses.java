package dev.shortener.app.web;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DataAccessResourceFailureException;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ProblemDetail;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.servlet.mvc.method.annotation.ResponseEntityExceptionHandler;

import dev.shortener.app.link.CodeSpaceExhaustedException;
import dev.shortener.app.link.InvalidUrlException;
import dev.shortener.app.link.LinkNotFoundException;

/**
 * Maps every error to an RFC 9457 {@code application/problem+json} body with {@code status},
 * {@code title} and, where a client can act on it, a machine-readable {@code code}. Spring MVC's
 * own exceptions (unknown route, wrong method, ...) are handled by the superclass, which also
 * produces problem details.
 */
@RestControllerAdvice
public class ProblemResponses extends ResponseEntityExceptionHandler {

    private static final Logger log = LoggerFactory.getLogger(ProblemResponses.class);

    @ExceptionHandler(InvalidUrlException.class)
    ResponseEntity<ProblemDetail> invalidUrl(InvalidUrlException e) {
        return problem(HttpStatus.BAD_REQUEST, "invalid_url", e.getMessage());
    }

    @ExceptionHandler(MalformedRequestException.class)
    ResponseEntity<ProblemDetail> malformedRequest(MalformedRequestException e) {
        return problem(HttpStatus.BAD_REQUEST, "malformed_request", e.getMessage());
    }

    @ExceptionHandler(RequestTooLargeException.class)
    ResponseEntity<ProblemDetail> requestTooLarge(RequestTooLargeException e) {
        return problem(HttpStatus.CONTENT_TOO_LARGE, "request_too_large", e.getMessage());
    }

    @ExceptionHandler(LinkNotFoundException.class)
    ResponseEntity<ProblemDetail> notFound(LinkNotFoundException e) {
        return problem(HttpStatus.NOT_FOUND, "not_found", "no link exists for this code");
    }

    @ExceptionHandler(CodeSpaceExhaustedException.class)
    ResponseEntity<ProblemDetail> codeSpaceExhausted(CodeSpaceExhaustedException e) {
        log.error("Could not allocate a short code: {}", e.getMessage());
        return problem(HttpStatus.SERVICE_UNAVAILABLE, "code_space_exhausted",
                "could not allocate a short code, try again later");
    }

    @ExceptionHandler(DataAccessResourceFailureException.class)
    ResponseEntity<ProblemDetail> databaseUnavailable(DataAccessResourceFailureException e) {
        log.error("Database unavailable: {}", e.getMessage());
        return problem(HttpStatus.SERVICE_UNAVAILABLE, "service_unavailable",
                "storage is temporarily unavailable");
    }

    @ExceptionHandler(RuntimeException.class)
    ResponseEntity<ProblemDetail> unexpected(RuntimeException e) {
        log.error("Unhandled error", e);
        return problem(HttpStatus.INTERNAL_SERVER_ERROR, "internal_error", "unexpected server error");
    }

    /** Builds a problem response; shared with other controllers' advice via the same shape. */
    public static ResponseEntity<ProblemDetail> problem(HttpStatus status, String code, String detail) {
        ProblemDetail body = ProblemDetail.forStatusAndDetail(status, detail);
        body.setProperty("code", code);
        return ResponseEntity.status(status)
                .contentType(MediaType.APPLICATION_PROBLEM_JSON)
                .body(body);
    }
}
