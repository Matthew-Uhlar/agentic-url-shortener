package dev.shortener.app.code;

/** Produces candidate short codes. Uniqueness is enforced by storage, not by the generator. */
@FunctionalInterface
public interface CodeGenerator {

    /** Returns a new code that satisfies {@link ShortCodeFormat#isWellFormed(CharSequence)}. */
    String next();
}
