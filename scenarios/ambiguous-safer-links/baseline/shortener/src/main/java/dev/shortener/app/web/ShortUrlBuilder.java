package dev.shortener.app.web;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

/** Builds public short URLs from {@code SHORTENER_BASE_URL}. */
@Component
public class ShortUrlBuilder {

    private final String baseUrl;

    public ShortUrlBuilder(@Value("${shortener.base-url}") String baseUrl) {
        this.baseUrl = stripTrailingSlashes(baseUrl.trim());
    }

    public String forCode(String code) {
        return baseUrl + "/" + code;
    }

    private static String stripTrailingSlashes(String value) {
        int end = value.length();
        while (end > 0 && value.charAt(end - 1) == '/') {
            end--;
        }
        return value.substring(0, end);
    }
}
