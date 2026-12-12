package demo;

import java.util.List;
import java.util.Map;
import java.util.StringJoiner;

/** Emits the maps, lists, strings, booleans and integral values used in reports. */
public final class Json {
    private Json() {}

    public static String encode(Object value) {
        return switch (value) {
            case String s -> quote(s);
            case Number n -> n.toString();
            case Boolean b -> b.toString();
            case Map<?, ?> map -> {
                var result = new StringJoiner(",", "{", "}");
                map.forEach((key, item) -> result.add(quote((String) key) + ":" + encode(item)));
                yield result.toString();
            }
            case List<?> list -> {
                var result = new StringJoiner(",", "[", "]");
                list.forEach(item -> result.add(encode(item)));
                yield result.toString();
            }
            default -> throw new IllegalArgumentException("Unsupported report value");
        };
    }

    private static String quote(String s) {
        var result = new StringBuilder().append('"');
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"' -> result.append("\\\"");
                case '\\' -> result.append("\\\\");
                default -> {
                    if (c < 32) result.append(String.format("\\u%04x", (int) c));
                    else result.append(c);
                }
            }
        }
        return result.append('"').toString();
    }
}
