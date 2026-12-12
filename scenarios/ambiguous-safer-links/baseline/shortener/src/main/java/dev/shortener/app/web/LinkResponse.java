package dev.shortener.app.web;

import dev.shortener.app.link.Link;

/** JSON representation of a link, shared by create and get. */
public record LinkResponse(String code, String shortUrl, String url, String createdAt) {

    static LinkResponse of(Link link, ShortUrlBuilder shortUrls) {
        return new LinkResponse(link.code(), shortUrls.forCode(link.code()), link.url(),
                link.createdAt().toString());
    }
}
