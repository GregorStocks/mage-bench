package mage.client.bridge;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;

import java.io.BufferedWriter;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.time.Instant;
import java.util.LinkedHashMap;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import java.util.function.IntSupplier;

/** One game's calls for one seat. The client can reuse a JSON-RPC id, even on consecutive calls. */
final class McpCallLog implements AutoCloseable {
    private static final Gson JSON = new GsonBuilder().disableHtmlEscaping().create();
    private final UUID gameId;
    private final int seat;
    private final String player;
    private final BufferedWriter writer;
    private long issued;
    private long written;

    McpCallLog(Path path, UUID gameId, int seat, String player) throws IOException {
        this.gameId = gameId;
        this.seat = seat;
        this.player = player;
        writer = Files.newBufferedWriter(path, StandardOpenOption.CREATE_NEW);
    }

    record Call(long seq, JsonElement rpcId, JsonObject params, String startedAt, long startNanos) {}

    synchronized Call begin(JsonElement rpcId, JsonObject params) {
        return new Call(++issued, rpcId, params, Instant.now().toString(), System.nanoTime());
    }

    // Never hold the writer lock while running a tool. A blocked pass can overlap another call.
    void complete(Call call, McpServer.ToolReply reply, Object error, IntSupplier observedSeq) {
        var event = new LinkedHashMap<String, Object>();
        event.put("type", "tool_call");
        event.put("game_id", gameId);
        event.put("seat", seat);
        event.put("player", player);
        event.put("seq", call.seq());
        event.put("call_id", gameId + ":" + seat + ":" + call.seq());
        event.put("rpc_id", call.rpcId());
        event.put("started_at", call.startedAt());
        event.put("ts", Instant.now().toString());
        event.put("latency_ms", TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - call.startNanos()));
        var params = call.params();
        if (params != null) {
            event.put("tool", params.get("name"));
            event.put("arguments", params.has("arguments") ? params.get("arguments") : new JsonObject());
            // Do not persist arbitrary client metadata, authentication or transport headers.
            if (params.has("_meta") && params.get("_meta").isJsonObject()) {
                var meta = params.getAsJsonObject("_meta");
                if (meta.has("response_seq")) {
                    event.put("response_seq", meta.get("response_seq"));
                    event.put("model_call_id", meta.get("model_call_id"));
                }
            }
        }
        if (reply == null) {
            event.put("rpc_error", error);
        } else {
            event.put("text", reply.content().getFirst().get("text"));
            event.put("result", reply.structuredContent());
        }
        // Decision replies carry their own authoritative sequence. For informational tools
        // and protocol failures record the seat's observed position without calling another tool.
        event.put("game_seq", reply != null && reply.structuredContent().containsKey("game_seq")
                ? reply.structuredContent().get("game_seq") : observedSeq.getAsInt());
        append(JSON.toJson(event));
    }

    private synchronized void append(String line) {
        try {
            writer.write(line);
            writer.newLine();
            written++;
        } catch (IOException failure) {
            throw new UncheckedIOException(failure);
        }
    }

    @Override
    public synchronized void close() throws IOException {
        writer.close();
        // A write failure must also fail service release, even if the client ignored its RPC error.
        if (written != issued) {
            throw new IOException("Incomplete MCP log for " + player + ": " + written + " of " + issued);
        }
    }
}
