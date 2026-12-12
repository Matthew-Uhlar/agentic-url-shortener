package dev.shortener.app.link;

/** The submitted destination URL is not acceptable. The message is safe to show to clients. */
public class InvalidUrlException extends RuntimeException {

    public InvalidUrlException(String message) {
        super(message);
    }
}
