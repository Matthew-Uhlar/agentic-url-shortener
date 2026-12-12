package demo;

import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.lang.Class;
import java.lang.Exception;
import java.lang.IllegalArgumentException;
import java.lang.String;
import java.lang.System;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.nio.charset.StandardCharsets;
import java.util.Base64;

/** Child-side adapter. Only the parent computes verdicts. */
public final class Probe {
    private Probe() {}

    public static void main(String[] args) throws Exception {
        Class<ShortCode> type = ShortCode.class;
        int modifiers = type.getModifiers();
        if (!Modifier.isPublic(modifiers) || !Modifier.isFinal(modifiers) || Modifier.isAbstract(modifiers)
                || type.isInterface() || type.isEnum() || type.isRecord()) {
            throw new IllegalArgumentException("expected public final class demo.ShortCode");
        }
        Method method = type.getDeclaredMethod("isValid", String.class);
        if (!Modifier.isPublic(method.getModifiers()) || !Modifier.isStatic(method.getModifiers())
                || method.getReturnType() != boolean.class) {
            throw new IllegalArgumentException("expected public static boolean isValid(String)");
        }
        BufferedReader input = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.US_ASCII));
        BufferedWriter output = new BufferedWriter(new OutputStreamWriter(System.out, StandardCharsets.US_ASCII));
        String line;
        int count = 0;
        while ((line = input.readLine()) != null) {
            // The trusted coordinator bounds the entire request before sending it.
            if (++count > 1100 || line.length() < 33 || line.length() > 5497 || line.charAt(32) != '\t') {
                throw new IllegalArgumentException("invalid request framing");
            }
            String encoded = line.substring(33);
            String value = encoded.equals("-") ? null
                    : new String(Base64.getDecoder().decode(encoded), StandardCharsets.UTF_8);
            boolean result = ShortCode.isValid(value);
            output.write(line, 0, 32);
            output.write(result ? "\ttrue\n" : "\tfalse\n");
        }
        output.flush();
    }
}
