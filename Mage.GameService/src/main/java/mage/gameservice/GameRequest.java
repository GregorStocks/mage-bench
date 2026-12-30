package mage.gameservice;

import com.google.gson.Gson;
import com.google.gson.JsonObject;
import mage.client.util.AiPuppeteerConfig;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashSet;
import java.util.Locale;
import java.util.Map;

/** Inputs are resolved by the caller. One service game always owns a single XMage game. */
record GameRequest(Path directory, AiPuppeteerConfig match, String choosingPlayer,
                   boolean skipInitShuffling, int timeoutSeconds) {
    private static final Gson JSON = new Gson();

    static GameRequest parse(JsonObject body, int agentsPerTable) {
        var match = JSON.fromJson(body, AiPuppeteerConfig.class);
        require(match.getGameType() != null && !match.getGameType().isBlank(), "Missing gameType");
        require(match.getDeckType() != null && !match.getDeckType().isBlank(), "Missing deckType");
        if (body.has("winsNeeded")) {
            require(body.get("winsNeeded").isJsonPrimitive() && body.getAsJsonPrimitive("winsNeeded").isNumber()
                    && "1".equals(body.get("winsNeeded").getAsString()), "Only single-game matches are supported");
        }
        require(match.getPlayers() != null && match.getPlayers().size() >= 2, "At least two players required");
        var names = new HashSet<String>();
        for (var seat : match.getPlayers()) {
            require(seat != null && seat.name != null && !seat.name.isBlank(), "Missing player name");
            require(names.add(seat.name.toLowerCase(Locale.ROOT)), "Duplicate player " + seat.name);
            if ("agent".equals(seat.type)) {
                seat.type = "bridge";
            }
            var type = seat.getPlayerType();
            require(type.isWorkablePlayer() && type.isAI() == seat.isBot() && (seat.ai == null || seat.isBot()),
                    "Invalid AI for " + seat.name);
            require(seat.deck != null && Path.of(seat.deck).isAbsolute() && Files.isRegularFile(Path.of(seat.deck)),
                    "Expected an absolute deck file for " + seat.name);
        }
        require(match.getBridgeCount() <= agentsPerTable, "Too many agent seats for this service");
        String choosing = string(body, "choosingPlayer");
        require(choosing.isEmpty() || match.getPlayers().stream().anyMatch(p -> p.name.equals(choosing)),
                "Unknown choosingPlayer");
        Path directory = Path.of(string(body, "gameDir"));
        require(directory.isAbsolute(), "gameDir must be absolute");
        require(body.has("timeoutSeconds") && body.get("timeoutSeconds").isJsonPrimitive()
                && body.getAsJsonPrimitive("timeoutSeconds").isNumber(), "Missing timeoutSeconds");
        int timeout = Integer.parseInt(body.get("timeoutSeconds").getAsString());
        require(timeout > 0, "timeoutSeconds must be positive");
        require(body.has("skipInitShuffling") && body.get("skipInitShuffling").isJsonPrimitive()
                && body.getAsJsonPrimitive("skipInitShuffling").isBoolean(), "Missing skipInitShuffling");
        return new GameRequest(directory.normalize(), match, choosing, body.get("skipInitShuffling").getAsBoolean(), timeout);
    }

    private static String string(JsonObject body, String key) {
        require(body.has(key) && body.get(key).isJsonPrimitive() && body.getAsJsonPrimitive(key).isString(),
                "Expected string " + key);
        return body.get(key).getAsString();
    }

    private static void require(boolean valid, String message) {
        if (!valid) {
            throw new IllegalArgumentException(message);
        }
    }

    Map<String, Object> tableOptions(int timeout) {
        return Map.of("gameDir", directory.toString(), "playersConfig", match, "timeout", timeout,
                "choosingPlayer", choosingPlayer, "skipInitShuffling", skipInitShuffling, "winsNeeded", 1);
    }
}
