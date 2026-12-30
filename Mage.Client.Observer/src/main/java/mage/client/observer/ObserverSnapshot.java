package mage.client.observer;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import mage.view.GameView;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;

/** One deserialized view and its bounded chat history. Neither is mutated after publication. */
record ObserverSnapshot(GameView view, List<JsonObject> events) {
    static final int HISTORY = 24;

    ObserverSnapshot withEvent(JsonObject event) {
        var visible = event.deepCopy();
        if (event.get("type").getAsString().equals("game_action")) {
            visible.addProperty("message", ObserverGameEventLogger.stripHtml(event.get("message").getAsString()));
        }
        var next = new ArrayList<>(events);
        if (next.size() == HISTORY) {
            next.removeFirst();
        }
        next.add(visible);
        return new ObserverSnapshot(view, List.copyOf(next));
    }

    /** Use the /games/live wire format. Render on the reader's thread, never in a callback. */
    JsonObject toJson(boolean running) {
        var state = ObserverGameEventLogger.snapshot(view, view.getTurn(), new HashMap<>());
        state.addProperty("gameSeq", view.getGameSeq());
        state.add("activePlayer", state.remove("active_player"));
        state.add("priorityPlayer", state.remove("priority_player"));
        var players = state.getAsJsonArray("players");
        int index = 0;
        for (var player : view.getPlayers()) {
            var row = players.get(index++).getAsJsonObject();
            row.add("libraryCount", row.remove("library_count"));
            row.add("handCount", row.remove("hand_count"));
            row.add("isActive", row.remove("is_active"));
            row.add("hasLeft", row.remove("has_left"));
            row.addProperty("hasPriority", player.hasPriority());
            // XMage marks the chooser even before anyone has priority. Service games
            // have no chess clock, so don't present this as remaining clock time.
            row.addProperty("deciding", running && player.isTimerActive());
        }
        var recent = new JsonArray();
        events.forEach(recent::add);
        state.add("events", recent);
        return state;
    }
}
