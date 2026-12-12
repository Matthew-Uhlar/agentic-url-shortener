package dev.shortener.workflow;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeSet;

/** Shared engine ordering for persisted tasks and bounded preview plans. */
public final class TaskOrder {
    private TaskOrder() {}

    public interface Node {
        String key();
        int seq();
        List<String> dependsOn();
    }

    public static <T extends Node> List<T> order(List<T> tasks) {
        Map<String, T> byKey = new HashMap<>();
        for (T task : tasks) {
            if (byKey.put(task.key(), task) != null) {
                throw new IllegalStateException("duplicate task " + task.key());
            }
        }
        Map<String, Integer> indegree = new HashMap<>();
        Map<String, List<String>> children = new HashMap<>();
        for (T t : byKey.values()) {
            indegree.putIfAbsent(t.key(), 0);
            for (String d : t.dependsOn()) {
                if (!byKey.containsKey(d)) {
                    throw new IllegalStateException("task " + t.key() + " depends on missing task " + d);
                }
                indegree.merge(t.key(), 1, Integer::sum);
                children.computeIfAbsent(d, k -> new ArrayList<>()).add(t.key());
            }
        }
        TreeSet<T> ready = new TreeSet<>((a, b) -> a.seq() != b.seq() ? Integer.compare(a.seq(), b.seq()) : a.key().compareTo(b.key()));
        indegree.forEach((k, n) -> {
            if (n == 0) {
                ready.add(byKey.get(k));
            }
        });
        List<T> out = new ArrayList<>();
        while (!ready.isEmpty()) {
            T t = ready.pollFirst();
            out.add(t);
            for (String c : children.getOrDefault(t.key(), List.of())) {
                if (indegree.merge(c, -1, Integer::sum) == 0) {
                    ready.add(byKey.get(c));
                }
            }
        }
        if (out.size() != byKey.size()) {
            throw new IllegalStateException("task graph has a cycle");
        }
        return out;
    }
}
