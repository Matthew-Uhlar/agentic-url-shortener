package dev.shortener.workflow;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import java.util.List;
import org.junit.jupiter.api.Test;

class TaskOrderTest {
    record Step(String key, int seq, List<String> dependsOn) implements TaskOrder.Node {}

    @Test
    void joinsWaitForAllParentsAndTiesOrderByKey() {
        var root = new Step("root", 4, List.of());
        var a = new Step("a", 3, List.of("root"));
        var b = new Step("b", 3, List.of("root"));
        var join = new Step("join", 1, List.of("a", "b"));
        assertEquals(List.of(root, a, b, join), TaskOrder.order(List.of(join, b, a, root)));
    }

    @Test
    void rejectsMissingCyclicAndDuplicateTasks() {
        var a = new Step("a", 1, List.of("b"));
        var b = new Step("b", 2, List.of("a"));
        assertThrows(IllegalStateException.class, () -> TaskOrder.order(List.of(a)));
        assertThrows(IllegalStateException.class, () -> TaskOrder.order(List.of(a, b)));
        var root = new Step("root", 1, List.of());
        assertThrows(IllegalStateException.class, () -> TaskOrder.order(List.of(root, root)));
    }
}
