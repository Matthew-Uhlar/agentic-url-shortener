package dev.shortener.app.web;

/** The request body exceeds the configured limit. */
public class RequestTooLargeException extends RuntimeException {

    public RequestTooLargeException(int limitBytes) {
        super("request body must be at most " + limitBytes + " bytes");
    }
}
