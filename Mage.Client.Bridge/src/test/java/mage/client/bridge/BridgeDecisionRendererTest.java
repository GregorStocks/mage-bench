package mage.client.bridge;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.google.gson.ToNumberPolicy;
import mage.client.bridge.tools.ActionResult;
import mage.client.bridge.tools.ChooseActionTool;
import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class BridgeDecisionRendererTest {
    private static final Gson GSON = new GsonBuilder().setObjectToNumberStrategy(ToNumberPolicy.LONG_OR_DOUBLE).create();
    private record Call(String tool, JsonObject arguments, JsonObject result, List<String> text) {
    }

    private static Call[] calls() throws IOException {
        String fixture = Files.readString(Path.of("..", "tests", "fixtures", "player_decisions.json"));
        return GSON.fromJson(fixture, Call[].class);
    }

    /** Replay the same service responses as the Python client tests through the real MCP dispatch. */
    private static final class ScriptedHandler extends BridgeCallbackHandler {
        private JsonObject response;

        ScriptedHandler(BridgeMageClient client) {
            super(client);
        }

        @Override
        public ActionResult passPriority(String until, Long cursor) {
            return GSON.fromJson(response, ActionResult.class);
        }

        @Override
        public ActionResult getActionChoicesSafe(Long cursor) {
            return GSON.fromJson(response, ActionResult.class);
        }

        @Override
        public ChooseActionTool.Result chooseAction(Integer index, String id, Boolean answer, Integer amount,
                int[] amounts, Integer pile, String text, String[] manaPlan, Boolean autoTap,
                String[] attackers, String[] blockers) {
            return GSON.fromJson(response, ChooseActionTool.Result.class);
        }

        String call(McpServer server, Call call, boolean resetReferences) {
            response = call.result();
            var params = new JsonObject();
            params.addProperty("name", call.tool());
            params.add("arguments", call.arguments());
            if (resetReferences) {
                params.add("_meta", GSON.toJsonTree(Map.of("reset_card_references", true)));
            }
            String request = GSON.toJson(Map.of("jsonrpc", "2.0", "id", 1, "method", "tools/call", "params", params));
            McpServer.Reply reply = server.dispatch(request, this);
            JsonObject body = JsonParser.parseString(new String(reply.body(), StandardCharsets.UTF_8)).getAsJsonObject();
            assertThat(body.has("error")).as(body.toString()).isFalse();
            var result = body.getAsJsonObject("result");
            assertThat(result.get("structuredContent")).isEqualTo(call.result());
            var content = result.getAsJsonArray("content");
            assertThat(content.size()).isOne();
            assertThat(content.get(0).getAsJsonObject().get("type").getAsString()).isEqualTo("text");
            return content.get(0).getAsJsonObject().get("text").getAsString();
        }
    }

    @Test
    void returnsCompactDecisionsAndCompleteStructuredResults() throws IOException {
        var client = new BridgeMageClient("Alice");
        var handler = new ScriptedHandler(client);
        try {
            var server = new McpServer(client);
            Call[] calls = calls();
            for (Call call : calls) {
                assertThat(handler.call(server, call, false)).isEqualTo(String.join("\n", call.text()));
            }
            assertThat(handler.call(server, calls[0], false)).doesNotContain("Card Reference");
            assertThat(handler.call(server, calls[0], true)).isEqualTo(String.join("\n", calls[0].text()));

            var error = new Call("choose_action", new JsonObject(),
                GSON.toJsonTree(Map.of("success", false, "error", "Invalid target")).getAsJsonObject(), List.of());
            assertThat(JsonParser.parseString(handler.call(server, error, false))).isEqualTo(error.result());
        } finally {
            handler.shutdownProcessor("test complete");
            client.stop();
        }
    }

    @Test
    void separatesInterruptedBlocksFromTheNextDecision() {
        var result = new ChooseActionTool.Result();
        result.action_pending = true;
        result.action_taken = "batch_block";
        result.success = false;
        result.interrupted = true;
        result.retryable = false;
        result.declared = List.of(Map.of("id", "p5", "blocks", "p1"));
        result.message = "Pick triggered ability";

        assertThat(new BridgeDecisionRenderer().render(result, false))
            .startsWith("## Combat result\np5 blocks p1.\nBatch interrupted.\nDo not retry this batch.\n\n## Decision\n")
            .contains("Message: Pick triggered ability");
    }

    @Test
    void rejectsInvalidMetadataBeforeExecutingTheTool() {
        var client = new BridgeMageClient("Alice");
        try {
            var server = new McpServer(client);
            var response = server.dispatch("""
                {"jsonrpc":"2.0","id":1,"method":"tools/call",
                 "params":{"name":"get_action_choices","_meta":{"reset_card_references":"yes"}}}
                """, client.getCallbackHandler());
            var body = JsonParser.parseString(new String(response.body(), StandardCharsets.UTF_8)).getAsJsonObject();
            assertThat(body.getAsJsonObject("error").get("message").getAsString())
                .isEqualTo("reset_card_references must be a boolean");
        } finally {
            client.stop();
        }
    }

    @Test
    void keepsBoardsAndReferencesPrivateAcrossSeatsResetsAndWarmGames() throws IOException {
        var client = new BridgeMageClient("warm-login");
        var other = new BridgeMageClient("second-login");
        try {
            var handler = client.getCallbackHandler();
            var first = GSON.fromJson(calls()[0].result(), ActionResult.class);
            var pending = new ActionResult();
            pending.action_pending = true;
            pending.response_type = "boolean";
            assertThat(handler.renderDecision(first, false)).contains("## Card Reference").doesNotContain("Private");
            assertThat(handler.renderDecision(pending, false)).contains("Alice", "Bob").doesNotContain("## Card Reference");

            var second = other.getCallbackHandler();
            assertThat(second.renderDecision(pending, false)).doesNotContain("Alice", "Bob");
            var delta = GSON.fromJson(calls()[1].result(), ActionResult.class);
            assertThatThrownBy(() -> second.renderDecision(delta, false))
                .isInstanceOf(IllegalStateException.class).hasMessageContaining("board cursor");
            assertThat(second.renderDecision(first, false)).contains("## Card Reference");
            handler.reset();
            assertThat(handler.renderDecision(pending, false)).doesNotContain("Alice", "Bob");
            assertThat(handler.renderDecision(first, false)).contains("## Card Reference");

            handler.setKeepAliveAfterGame(true);
            var fresh = handler.createFreshForNextGame(UUID.randomUUID(), "next-seat");
            assertThat(fresh.renderDecision(pending, false)).doesNotContain("Alice", "Bob");
            assertThat(fresh.renderDecision(first, false)).contains("## Card Reference");
        } finally {
            other.stop();
            client.stop();
        }
    }
}
