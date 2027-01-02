package mage.gameservice;

import com.google.gson.Gson;
import com.google.gson.JsonObject;
import mage.client.bridge.McpServer;
import mage.client.util.AiPuppeteerConfig;
import mage.constants.MatchBufferTime;
import mage.constants.MatchTimeLimit;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashSet;
import java.util.Locale;
import java.util.Map;

/** Inputs are resolved by the caller. One service game always owns a single XMage game. */
record GameRequest(Path directory, AiPuppeteerConfig match, String choosingPlayer,
                   boolean skipInitShuffling, int timeoutSeconds, MatchTimeLimit timeLimit,
                   MatchBufferTime bufferTime, int customStartLife) {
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
        for (int i = 0; i < match.getPlayers().size(); i++) {
            var seat = match.getPlayers().get(i);
            require(seat != null && seat.name != null && !seat.name.isBlank(), "Missing player name");
            require(!seat.name.contains("/") && !seat.name.contains("\\"), "Invalid player name " + seat.name);
            require(names.add(seat.name.toLowerCase(Locale.ROOT)), "Duplicate player " + seat.name);
            if ("agent".equals(seat.type)) {
                seat.type = "bridge";
            }
            if (body.getAsJsonArray("players").get(i).getAsJsonObject().has("tools")) {
                require(seat.isHeadless() && McpServer.validPlayerTools(seat.tools), "Invalid game tools for " + seat.name);
            }
            var type = seat.getPlayerType();
            require(type.isWorkablePlayer() && type.isAI() == seat.isBot() && (seat.ai == null || seat.isBot()),
                    "Invalid AI for " + seat.name);
            require(seat.maxInteractionsPerTurn == null || (seat.isHeadless() && seat.maxInteractionsPerTurn > 0),
                    "Invalid maxInteractionsPerTurn for " + seat.name);
            require(seat.deck != null && Path.of(seat.deck).isAbsolute() && Files.isRegularFile(Path.of(seat.deck)),
                    "Expected an absolute deck file for " + seat.name);
        }
        require(match.getBridgeCount() <= agentsPerTable, "Too many agent seats for this service");
        String choosing = string(body, "choosingPlayer");
        require(choosing.isEmpty() || match.getPlayers().stream().anyMatch(p -> p.name.equals(choosing)),
                "Unknown choosingPlayer");
        if (body.has("startingPlayer")) {
            String starter = string(body, "startingPlayer");
            require(choosing.isEmpty(), "Cannot set both choosingPlayer and startingPlayer");
            require(match.getPlayers().size() == 2 && match.getPlayers().stream().anyMatch(p -> p.name.equals(starter)),
                    "Expected a startingPlayer in a two-player match");
        }
        Path directory = Path.of(string(body, "gameDir"));
        require(directory.isAbsolute(), "gameDir must be absolute");
        int timeout = integer(body, "timeoutSeconds");
        require(timeout > 0, "timeoutSeconds must be positive");
        require(body.has("skipInitShuffling") && body.get("skipInitShuffling").isJsonPrimitive()
                && body.getAsJsonPrimitive("skipInitShuffling").isBoolean(), "Missing skipInitShuffling");
        MatchTimeLimit limit = MatchTimeLimit.valueOf(string(body, "matchTimeLimit"));
        MatchBufferTime buffer = MatchBufferTime.valueOf(string(body, "matchBufferTime"));
        int life = integer(body, "customStartLife");
        require(life >= 0, "customStartLife must be nonnegative");
        return new GameRequest(directory.normalize(), match, choosing, body.get("skipInitShuffling").getAsBoolean(),
                timeout, limit, buffer, life);
    }

    private static int integer(JsonObject body, String key) {
        require(body.has(key) && body.get(key).isJsonPrimitive() && body.getAsJsonPrimitive(key).isNumber(),
                "Expected integer " + key);
        return Integer.parseInt(body.get(key).getAsString());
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
                "choosingPlayer", choosingPlayer, "skipInitShuffling", skipInitShuffling, "winsNeeded", 1,
                "matchTimeLimit", timeLimit.name(), "matchBufferTime", bufferTime.name(), "customStartLife", customStartLife);
    }
}
