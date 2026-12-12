package dev.shortener.app.link;

/** No link exists for the requested code (or the code is malformed). */
public class LinkNotFoundException extends RuntimeException {

    public LinkNotFoundException() {
        super("link not found");
    }
}
