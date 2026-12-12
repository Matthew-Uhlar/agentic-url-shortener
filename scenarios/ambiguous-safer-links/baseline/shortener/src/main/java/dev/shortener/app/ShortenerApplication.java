package dev.shortener.app;

import java.time.Clock;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.context.annotation.Bean;

/** Entry point of the URL shortener service. */
@SpringBootApplication
public class ShortenerApplication {

    public static void main(String[] args) {
        SpringApplication.run(ShortenerApplication.class, args);
    }

    /** UTC clock shared by everything that stamps or compares times; replaceable in tests. */
    @Bean
    Clock clock() {
        return Clock.systemUTC();
    }
}
