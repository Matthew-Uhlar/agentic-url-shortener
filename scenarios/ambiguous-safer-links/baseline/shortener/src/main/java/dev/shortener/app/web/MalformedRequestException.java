package dev.shortener.app.web;

/** The request body could not be read as the expected JSON. Message is client safe. */
public class MalformedRequestException extends RuntimeException {

    public MalformedRequestException(String message) {
        super(message);
    }
}
