package mage.client.bridge;

import com.google.gson.JsonParser;
import com.google.gson.JsonPrimitive;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class McpCallLogTest {
    @TempDir Path dir;

    @Test
    void overlappingCallsKeepRequestOrderAndExactReplies() throws IOException {
        var file = dir.resolve("seat-0-mcp.jsonl");
        var params = JsonParser.parseString("""
                {"name":"choose_action","arguments":{"amounts":[1,1]},
                 "_meta":{"response_seq":7,"model_call_id":"call_3","unrelated":"private"}}
                """).getAsJsonObject();
        var id = new JsonPrimitive("reused");
        String text = "Next prompt\n<targets> & choices";
        var reply = new McpServer.ToolReply(List.of(Map.of("type", "text", "text", text)),
                Map.of("action_pending", true, "game_seq", 12), false);
        try (var log = new McpCallLog(file, UUID.randomUUID(), 0, "Alpha")) {
            var first = log.begin(id, params);
            var second = log.begin(id, params);
            log.complete(second, null, Map.of("code", -32603, "message", "failed"), () -> 11);
            log.complete(first, reply, null, () -> { throw new AssertionError("Must use result game_seq"); });
        }
        var lines = Files.readAllLines(file);
        assertThat(lines).hasSize(2);
        assertThat(lines).allSatisfy(line -> assertThat(line).doesNotContain("private"));
        var first = JsonParser.parseString(lines.getLast()).getAsJsonObject();
        var second = JsonParser.parseString(lines.getFirst()).getAsJsonObject();
        assertThat(first.get("seq").getAsInt()).isOne();
        assertThat(second.get("seq").getAsInt()).isEqualTo(2);
        assertThat(first.get("rpc_id")).isEqualTo(id);
        assertThat(first.get("arguments")).isEqualTo(params.get("arguments"));
        assertThat(first.get("text").getAsString()).isEqualTo(text);
        assertThat(first.get("game_seq").getAsInt()).isEqualTo(12);
        assertThat(first.get("response_seq").getAsInt()).isEqualTo(7);
        assertThat(first.get("model_call_id").getAsString()).isEqualTo("call_3");
        assertThat(second.get("game_seq").getAsInt()).isEqualTo(11);
        assertThat(second.getAsJsonObject("rpc_error").get("message").getAsString()).isEqualTo("failed");
    }

    @Test
    void releaseCannotSucceedWithAnUnwrittenCall() throws IOException {
        var log = new McpCallLog(dir.resolve("seat-0-mcp.jsonl"), UUID.randomUUID(), 0, "Alpha");
        log.begin(new JsonPrimitive(1), JsonParser.parseString("{\"name\":\"concede\"}").getAsJsonObject());
        assertThatThrownBy(log::close).isInstanceOf(IOException.class)
                .hasMessage("Incomplete MCP log for Alpha: 0 of 1");
    }
}
