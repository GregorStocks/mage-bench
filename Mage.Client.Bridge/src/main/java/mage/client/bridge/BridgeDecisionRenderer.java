package mage.client.bridge;

import mage.client.bridge.tools.ActionResult;
import mage.client.bridge.tools.ChooseActionTool;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.StringJoiner;
import java.util.regex.Pattern;
import java.util.stream.Collectors;

import static mage.client.bridge.BridgeBoardText.name;
import static mage.client.bridge.BridgeBoardText.names;

/** Owned by one game-specific handler. MCP requests can finish on different HTTP threads. */
final class BridgeDecisionRenderer {
    // BridgePublishedQueryBuilder emits "T3 Precombat Main/Precombat Main (Alice) YOUR_MAIN".
    private static final Pattern CONTEXT = Pattern.compile("T(\\d+)(?: (.*?))?(?:/.*| \\(.*)?");
    private final Set<String> seenCards = new HashSet<>();
    private List<Map<String, Object>> lastBoard = List.of();
    private Long lastCursor;

    synchronized void reset() {
        lastBoard = List.of();
        lastCursor = null;
        seenCards.clear();
    }

    synchronized String render(ActionResult action, boolean resetReferences) {
        boolean fullBoard = action.board != null;
        if (Boolean.TRUE.equals(action.board_unchanged) && !Objects.equals(lastCursor, action.board_cursor)) {
            throw new IllegalStateException("Unrecognized board cursor " + action.board_cursor);
        }
        var board = fullBoard ? action.board : lastBoard;
        var references = BridgeBoardText.newReferences(board, resetReferences ? Set.of() : seenCards);
        var lines = new ArrayList<String>();
        if (action instanceof ChooseActionTool.Result result && result.declared != null) {
            addCombatResult(lines, result);
        }
        if (!references.isEmpty()) {
            lines.add("## Card Reference");
            lines.addAll(references.values());
            lines.add("");
        }
        // As in the pilot, an omitted board repeats the public summary and hand counts.
        String player = "You";
        String mana = "";
        var players = new StringJoiner(" | ");
        for (var entry : board) {
            if (Boolean.TRUE.equals(entry.get("is_you"))) {
                if (fullBoard) player = name(entry);
                mana = BridgeBoardText.manaPool(entry);
            }
            players.add(BridgeBoardText.player(entry, fullBoard));
        }
        lines.add("## Decision\n");
        lines.add("[Decision 0, snapshot=0] Turn " + turnPhase(action.context) + " - " + player);
        lines.add("  Board: " + players);
        addContext(lines, action);
        lines.add("  Message: " + Objects.toString(action.message, ""));
        addChoices(lines, action);
        if (!mana.isEmpty()) lines.add("  Mana pool: " + mana);
        if (action.recent_chat != null && !action.recent_chat.isEmpty()) {
            lines.add("  Recent chat: " + String.join(" | ", action.recent_chat));
        }

        if (fullBoard) {
            lastBoard = board;
            lastCursor = action.board_cursor;
        }
        if (resetReferences) seenCards.clear();
        seenCards.addAll(references.keySet());
        return String.join("\n", lines);
    }

    private static void addCombatResult(List<String> lines, ChooseActionTool.Result result) {
        lines.add("## Combat result");
        if (result.declared.isEmpty()) {
            lines.add("batch_attack".equals(result.action_taken) ? "No attackers declared." : "No blocks declared.");
        }
        for (var declaration : result.declared) {
            var id = declaration.get("id");
            if (declaration.containsKey("blocks")) {
                lines.add(id + " blocks " + declaration.get("blocks") + ".");
            } else {
                lines.add("all".equals(id) ? "Declared all eligible attackers." : id + " attacks.");
            }
        }
        if (result.failed != null) {
            for (var failure : result.failed) {
                lines.add("Rejected " + failure.get("id") + " (" + failure.get("reason") + ").");
            }
        }
        if (Boolean.TRUE.equals(result.interrupted)) lines.add("Batch interrupted.");
        if (Boolean.FALSE.equals(result.retryable)) lines.add("Do not retry this batch.");
        lines.add("");
    }

    private static String turnPhase(String context) {
        if (context == null) return "0 PREGAME";
        var match = CONTEXT.matcher(context);
        if (!match.matches()) throw new IllegalArgumentException("Invalid decision context: " + context);
        String phase = match.group(2);
        if (phase == null || phase.isBlank()) {
            if (Integer.parseInt(match.group(1)) > 1) {
                throw new IllegalArgumentException("Missing phase in decision context: " + context);
            }
            return match.group(1) + " PREGAME";
        }
        return match.group(1) + " " + phase.strip().toUpperCase(Locale.ROOT).replace(' ', '_');
    }

    private static void addContext(List<String> lines, ActionResult action) {
        if (action.stack != null && !action.stack.isEmpty()) {
            lines.add("  Stack: [" + action.stack.stream().map(BridgeDecisionRenderer::stackItem)
                .collect(Collectors.joining(", ")) + "]");
        }
        if (action.combat != null && !action.combat.isEmpty()) {
            lines.add("  Combat: " + action.combat.stream().map(BridgeDecisionRenderer::combatGroup)
                .collect(Collectors.joining(" | ")));
        }
        if (action.combat_phase != null && !action.combat_phase.isEmpty()) {
            lines.add("  Combat Phase: " + action.combat_phase);
        }
        if (("blockers".equalsIgnoreCase(action.combat_phase) || "declare_blockers".equalsIgnoreCase(action.combat_phase))
                && action.incoming_attackers != null && !action.incoming_attackers.isEmpty()) {
            lines.add("  Incoming Attackers: " + action.incoming_attackers.stream()
                .map(BridgeDecisionRenderer::attacker).collect(Collectors.joining(", ")));
        }
        var lands = new StringJoiner(", ");
        if (action.untapped_lands != null) lands.add("Untapped lands: " + action.untapped_lands);
        if (action.land_drops_used != null) lands.add("Land drops remaining: " + (1 - action.land_drops_used));
        if (lands.length() > 0) lines.add("  " + lands);
    }

    private static String stackItem(Map<String, Object> item) {
        String label = item.get("source_card") instanceof String source && !source.isEmpty()
            && item.get("ability_text") instanceof String ability && !ability.isEmpty()
            ? source + " - " + ability : name(item);
        if (item.get("targets") instanceof List<?> targets && !targets.isEmpty()) {
            label += " -> " + names(targets);
        }
        return label;
    }

    private static String combatGroup(Map<String, Object> group) {
        String text = names((List<?>) group.get("attackers"));
        if (group.get("blockers") instanceof List<?> blockers && !blockers.isEmpty()) {
            text += " blocked by " + names(blockers);
        } else if (Boolean.TRUE.equals(group.get("blocked"))) {
            text += " (blocked)";
        }
        if (group.get("defending") instanceof String defender && !defender.isEmpty()) {
            text += " -> " + defender;
        }
        return text;
    }

    private static String attacker(Map<String, Object> attacker) {
        var extras = new StringJoiner(", ", " [", "]").setEmptyValue("");
        if (attacker.get("id") != null) extras.add("id=" + attacker.get("id"));
        String pt = BridgeBoardText.powerToughness(attacker);
        if (!pt.isEmpty()) extras.add(pt);
        return name(attacker) + extras;
    }

    private static String choice(Map<String, Object> choice) {
        String label = choice.get("name") instanceof String value && !value.isEmpty()
            ? value : (String) Objects.requireNonNull(choice.get("description"), "Missing choice label");
        var extras = new StringJoiner(", ", " [", "]").setEmptyValue("");
        if (choice.get("id") instanceof String id && !id.isEmpty()) extras.add("id=" + id);
        if (choice.get("action") instanceof String action && !action.isEmpty()) extras.add(action);
        if (choice.get("mana_cost") instanceof String cost && !cost.isEmpty()) extras.add(cost);
        return label + extras;
    }

    private static void addChoices(List<String> lines, ActionResult action) {
        boolean exact = action.total_min != null && action.total_min.equals(action.total_max);
        if (action.items != null && !action.items.isEmpty()) {
            var totals = new StringJoiner(", ", ": ", "").setEmptyValue("");
            if (exact) {
                totals.add("total=" + action.total_min);
            } else {
                if (action.total_min != null) totals.add("total_min=" + action.total_min);
                if (action.total_max != null) totals.add("total_max=" + action.total_max);
            }
            lines.add("  Items (" + action.items.size() + ")" + totals);
            for (int i = 0; i < action.items.size(); i++) {
                var item = action.items.get(i);
                var limits = new StringJoiner(", ", " [", "]").setEmptyValue("");
                if (item.containsKey("min")) limits.add("min=" + item.get("min"));
                if (item.containsKey("max")) limits.add("max=" + item.get("max"));
                lines.add("    " + i + ": " + Objects.requireNonNull(item.get("description")) + limits);
            }
        } else if (action.pile1 != null || action.pile2 != null) {
            lines.add("  Pile 1: [" + names(action.pile1) + "]");
            lines.add("  Pile 2: [" + names(action.pile2) + "]");
        } else if (action.choices != null) {
            lines.add("  Choices (" + action.choices.size() + "): " + action.choices.stream()
                .map(BridgeDecisionRenderer::choice).collect(Collectors.joining(", ")));
        } else {
            lines.add("  Choices (0): ");
        }

        if (action.message != null && action.message.contains("Pick triggered ability")) {
            lines.add("  NOTE: This decision only determines the order triggered abilities"
                + " are placed on the stack. Targets are chosen in separate decisions.");
        }
        if (action.respond_with != null && !action.respond_with.isEmpty()) {
            String instruction = exact ? action.respond_with.replace("sum between total_min and total_max",
                "sum must equal total (" + action.total_min + ")") : action.respond_with;
            lines.add("  Respond: " + instruction);
        } else if (action.response_type != null) {
            lines.add("  Response type: " + action.response_type);
        }
    }
}
