package dev.shortener.app.link;

import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

import dev.shortener.app.code.CodeGenerator;
import dev.shortener.app.code.SecureRandomCodeGenerator;

/** Wires the framework-free code generator into the application context. */
@Configuration(proxyBeanMethods = false)
class LinkConfiguration {

    @Bean
    CodeGenerator codeGenerator() {
        return new SecureRandomCodeGenerator();
    }
}
