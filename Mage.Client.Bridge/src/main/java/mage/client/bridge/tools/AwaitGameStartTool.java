package mage.client.bridge.tools;

import mage.client.bridge.BridgeCallbackHandler;

import java.util.UUID;

public class AwaitGameStartTool {

    public static class Result {
        @ResultField(description = "UUID of the game started at this table")
        public String game_id;
    }

    @Tool(name = "await_game_start", description = "Wait for START_GAME at the joined table.")
    public static Result execute(
            BridgeCallbackHandler handler,
            @Param(description = "Table UUID from the observer", required = true) String table_id) {
        var result = new Result();
        result.game_id = handler.awaitGameStart(UUID.fromString(table_id)).toString();
        return result;
    }
}
