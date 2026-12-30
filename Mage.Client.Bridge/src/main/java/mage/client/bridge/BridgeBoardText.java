package mage.client.bridge;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.StringJoiner;
import java.util.TreeMap;
import java.util.stream.Collectors;

/** The player-visible projection of one seat's board. Never consult the observer's game view. */
final class BridgeBoardText {
    private static final Set<String> BASIC_LANDS = Set.of(
        "Plains", "Island", "Swamp", "Mountain", "Forest", "Wastes",
        "Snow-Covered Plains", "Snow-Covered Island", "Snow-Covered Swamp",
        "Snow-Covered Mountain", "Snow-Covered Forest"
    );

    private BridgeBoardText() {
    }

    static String name(Object card) {
        if (card instanceof String label) {
            return label;
        }
        return (String) Objects.requireNonNull(((Map<?, ?>) card).get("name"), "Missing card or player name");
    }

    static String names(List<?> cards) {
        return cards.stream().map(BridgeBoardText::name).collect(Collectors.joining(", "));
    }

    static String powerToughness(Map<?, ?> card) {
        if (card.get("power") == null) {
            return "";
        }
        return card.get("power") + "/" + Objects.requireNonNull(card.get("toughness"), "Missing toughness");
    }

    private static String permanent(Object entry) {
        var card = (Map<?, ?>) entry;
        String name = name(card);
        String pt = powerToughness(card);
        if (!pt.isEmpty()) {
            name += " " + pt;
        }
        var extras = new ArrayList<String>();
        if (Boolean.TRUE.equals(card.get("tapped"))) extras.add("tapped");
        if (Boolean.TRUE.equals(card.get("summoning_sick"))) extras.add("sick");
        if (Boolean.TRUE.equals(card.get("face_down"))) extras.add("face_down");
        if (card.get("loyalty") != null) extras.add("loyalty=" + card.get("loyalty"));
        if (card.get("counters") instanceof Map<?, ?> counters) {
            counters.forEach((key, count) -> extras.add(key + "=" + count));
        }
        if (card.get("original_card") instanceof String original && !original.isEmpty()) {
            extras.add("copy of " + original);
        } else if (Boolean.TRUE.equals(card.get("copy"))) {
            extras.add("copy");
        }
        if (Boolean.TRUE.equals(card.get("token"))) extras.add("token");
        return extras.isEmpty() ? name : name + " (" + String.join(", ", extras) + ")";
    }

    static String player(Map<String, Object> player, boolean fullBoard) {
        var text = new StringBuilder(name(player)).append(": ")
            .append(Objects.requireNonNull(player.get("life"), "Missing life")).append("hp");
        if (fullBoard && Boolean.TRUE.equals(player.get("is_you"))) {
            if (player.get("hand") instanceof List<?> hand && !hand.isEmpty()) {
                text.append(" hand=[").append(names(hand)).append("]");
            } else {
                text.append(" hand=0");
            }
        } else if (player.get("hand_size") instanceof Number size && size.intValue() > 0) {
            text.append(" hand=").append(size);
        }
        text.append(" lib=").append(Objects.requireNonNull(player.get("library_size"), "Missing library size"));
        if (player.get("counters") instanceof Map<?, ?> counters) {
            counters.forEach((key, count) -> text.append(" ").append(key).append("=").append(count));
        }
        if (player.get("battlefield") instanceof List<?> field && !field.isEmpty()) {
            text.append(" bf=[").append(field.stream().map(BridgeBoardText::permanent)
                .collect(Collectors.joining(", "))).append("]");
        }
        if (player.get("graveyard") instanceof List<?> graveyard && !graveyard.isEmpty()) {
            text.append(" gy=[").append(names(graveyard)).append("]");
        }
        if (player.get("exile") instanceof List<?> exile && !exile.isEmpty()) {
            text.append(" exile=[").append(names(exile)).append("]");
        }
        return text.toString();
    }

    static String manaPool(Map<String, Object> player) {
        var pool = new StringJoiner(", ");
        if (player.get("mana_pool") instanceof Map<?, ?> mana) {
            mana.forEach((color, count) -> {
                if (((Number) count).intValue() > 0) pool.add(color + "=" + count);
            });
        }
        return pool.toString();
    }

    static Map<String, String> newReferences(List<Map<String, Object>> board, Set<String> seen) {
        var references = new TreeMap<String, String>();
        for (var player : board) {
            for (String zone : List.of("hand", "battlefield", "graveyard", "exile", "commanders")) {
                if ("hand".equals(zone) && !Boolean.TRUE.equals(player.get("is_you"))) continue;
                if (!(player.get(zone) instanceof List<?> cards)) continue;
                for (Object value : cards) {
                    if (!(value instanceof Map<?, ?> card) || !(card.get("rules") instanceof List<?> rules)
                            || rules.isEmpty()) continue;
                    String name = name(card);
                    if (seen.contains(name) || BASIC_LANDS.contains(name) || references.containsKey(name)) continue;
                    references.put(name, reference(card, rules));
                }
            }
        }
        return references;
    }

    private static String reference(Map<?, ?> card, List<?> rules) {
        var text = new StringBuilder("- ").append(name(card));
        if (card.get("mana_cost") instanceof String cost && !cost.isEmpty()) text.append(" ").append(cost);
        if (Boolean.TRUE.equals(card.get("is_land"))) text.append(" -- Land");
        String pt = powerToughness(card);
        if (!pt.isEmpty()) text.append(" ").append(pt);
        String oracle = rules.stream().map(String.class::cast).collect(Collectors.joining(" / "));
        if (!oracle.isEmpty()) text.append(": ").append(oracle.replace("\n", " / "));
        return text.toString();
    }
}
