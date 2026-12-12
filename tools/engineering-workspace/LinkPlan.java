import dev.shortener.workflow.TaskOrder;
import java.util.ArrayList;
import java.util.List;

/** Bounded synthesis over the existing engine's dependency ordering.
 * Input is two validated integers and an optional fixed repair strategy. */
public final class LinkPlan {
    private record Step(String key, int seq, List<String> dependsOn) implements TaskOrder.Node {}

    public static void main(String[] args) {
        if (args.length == 1 && args[0].equals("rules")) {
            var steps = List.of(new Step("source", 0, List.of()),
                    new Step("rules", 1, List.of("source")),
                    new Step("compile", 2, List.of("source")),
                    new Step("contract", 3, List.of("compile")),
                    new Step("cases", 4, List.of("rules")),
                    new Step("activate", 5, List.of("contract", "cases")));
            for (Step step : TaskOrder.order(steps)) {
                System.out.println(step.key() + "\t" + String.join(",", step.dependsOn()));
            }
            return;
        }
        boolean repair = args.length == 3 && args[2].equals("explicit-deadline");
        if (args.length != 2 && !repair) throw new IllegalArgumentException("invalid strategy");
        int minutes = Integer.parseInt(args[0]);
        int capacity = Integer.parseInt(args[1]);
        if (minutes < 1 || minutes > 1440 || capacity < 1 || capacity > 2048) {
            throw new IllegalArgumentException("outside link policy bounds");
        }
        List<Step> graph = new ArrayList<>();
        List<String> edits = new ArrayList<>();
        if (minutes != 60) edits.add("lifetime");
        if (capacity != 1024) edits.add("capacity");
        if (edits.isEmpty()) throw new IllegalArgumentException("no change");
        if (repair) edits.add("explicit-deadline");

        graph.add(new Step("source", 0, List.of()));
        graph.add(new Step("integrate", 1, edits));
        for (String edit : edits) graph.add(new Step(edit, 2, List.of("source")));
        graph.add(new Step("contract-review", 3, List.of("integrate")));
        graph.add(new Step("compile", 4, List.of("contract-review")));
        graph.add(new Step("contract", 5, List.of("compile")));

        String ttl = "Duration.ofHours(1)";
        int slots = 1024;
        String constructor = null;
        String deadline = "";
        for (Step step : TaskOrder.order(graph)) {
            switch (step.key()) {
                case "lifetime" -> ttl = "Duration.ofMinutes(" + minutes + ")";
                case "capacity" -> slots = capacity;
                case "explicit-deadline" -> deadline = ", true";
                case "integrate" -> constructor = "this(Clock.systemUTC(), " + ttl + ", " + slots + deadline + ");";
            }
            System.out.println(step.key() + "\t" + String.join(",", step.dependsOn()));
        }
        System.out.println(constructor);
    }
}
