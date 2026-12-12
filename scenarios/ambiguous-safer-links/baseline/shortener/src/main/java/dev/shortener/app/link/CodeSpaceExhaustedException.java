package dev.shortener.app.link;

/** Every attempt to find a free code collided with an existing one. */
public class CodeSpaceExhaustedException extends RuntimeException {

    public CodeSpaceExhaustedException(int attempts) {
        super("no free short code after " + attempts + " attempts");
    }
}
