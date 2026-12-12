package dev.shortener.app.link;

import java.time.Instant;

/** A stored short link. {@code id} is internal; {@code code} is the public identifier. */
public record Link(long id, String code, String url, Instant createdAt) {
}
