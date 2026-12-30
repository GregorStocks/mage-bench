package mage.client.bridge.tools;

import mage.client.bridge.BridgeCallbackHandler;

import java.util.UUID;

/** Worker-only command. The observer starts the match after all seats have joined. */
public class JoinTableTool {

    public static class Result {
        @ResultField(description = "Whether the seat was joined")
        public Boolean joined;
    }

    @Tool(name = "join_table", description = "Join a specific table with a fresh player and deck.")
    public static Result execute(
            BridgeCallbackHandler handler,
            @Param(description = "Absolute path to the deck file (.dck)", required = true) String deck_path,
            @Param(description = "Table UUID from the observer", required = true) String table_id,
            @Param(description = "Player name for this game", required = true) String player_name) {
        handler.joinNextTable(deck_path, UUID.fromString(table_id), player_name);
        var result = new Result();
        result.joined = true;
        return result;
    }
}
