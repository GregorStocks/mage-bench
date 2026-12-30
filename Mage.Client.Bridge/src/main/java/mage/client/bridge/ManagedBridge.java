package mage.client.bridge;

import com.google.gson.Gson;
import com.google.gson.JsonObject;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import mage.remote.WorkerControl;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.Phaser;
import java.util.concurrent.TimeUnit;

/** A private worker control listener and a separate, player-only MCP listener. */
final class ManagedBridge implements AutoCloseable {
    private static final Gson JSON = new Gson();
    private final BridgeMageClient client;
    private final HttpServer control;
    private final HttpServer players;
    private volatile Seat current;

    ManagedBridge(BridgeMageClient client) throws IOException {
        this.client = client;
        var loopback = new InetSocketAddress("127.0.0.1", 0);
        control = HttpServer.create(loopback, 0);
        control.setExecutor(Thread::startVirtualThread);
        control.createContext("/", WorkerControl.fromEnvironment().authenticated(this::command));
        players = HttpServer.create(loopback, 0);
        players.setExecutor(Thread::startVirtualThread);
        players.createContext("/", exchange -> McpServer.handleHttpRequest(exchange,
                body -> play(exchange.getRequestURI().getRawPath(), body)));
    }

    void start(Path portFile) throws IOException {
        players.start();
        control.start();
        WorkerControl.publishPort(portFile, control.getAddress().getPort());
    }

    @Override
    public void close() throws IOException {
        players.stop(0);
        control.stop(0);
        synchronized (this) {
            // An unexpected disconnect can end the worker before /release.
            if (current != null) {
                current.close();
                current = null;
            }
        }
    }

    private void command(HttpExchange exchange) throws IOException {
        try (exchange) {
            if (!"POST".equals(exchange.getRequestMethod())) {
                exchange.sendResponseHeaders(405, -1);
                return;
            }
            int status = 200;
            Map<String, ?> result;
            try {
                JsonObject body = JSON.fromJson(
                        new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8), JsonObject.class);
                UUID table = UUID.fromString(body.get("tableId").getAsString());
                result = switch (exchange.getRequestURI().getPath()) {
                    case "/join" -> join(table, body);
                    case "/ready" -> ready(table);
                    case "/release" -> release(table, Path.of(body.get("finalView").getAsString()));
                    default -> throw new IllegalArgumentException("Unknown bridge command");
                };
            } catch (Exception failure) {
                status = 500;
                result = Map.of("error", failure.toString());
            }
            byte[] response = JSON.toJson(result).getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            exchange.sendResponseHeaders(status, response.length);
            exchange.getResponseBody().write(response);
        }
    }

    private synchronized Map<String, ?> join(UUID table, JsonObject body) throws IOException {
        if (current != null) {
            throw new IllegalStateException("Previous seat has not been released");
        }
        String name = body.get("name").getAsString();
        var mcp = body.has("tools")
                ? new McpServer(client, List.of(JSON.fromJson(body.get("tools"), String[].class)))
                : new McpServer(client);
        client.getCallbackHandler().joinNextTable(body.get("deck").getAsString(), table, name);
        BridgeCallbackHandler handler = client.getCallbackHandler();
        handler.setBridgeLogPath(body.get("bridgeLog").getAsString());
        handler.setErrorLogPath(body.get("errorLog").getAsString());
        // A warm handler inherits the previous seat's configuration. Each join owns its limit.
        handler.setMaxInteractionsPerTurn(body.has("maxInteractionsPerTurn")
                ? body.get("maxInteractionsPerTurn").getAsInt() : BridgeCallbackHandler.DEFAULT_MAX_INTERACTIONS_PER_TURN);
        current = new Seat(table, handler, mcp, body);
        return Map.of("login", client.getUsername());
    }

    private Seat requireSeat(UUID table) {
        Seat seat = current;
        if (seat == null || !seat.table.equals(table)) {
            throw new IllegalStateException("No seat for table " + table);
        }
        return seat;
    }

    private Map<String, ?> ready(UUID table) throws Exception {
        Seat seat = requireSeat(table);
        UUID game = seat.handler.awaitReady(table);
        return Map.of("gameId", game, "endpoint", "http://127.0.0.1:" + players.getAddress().getPort() + seat.path);
    }

    private synchronized Map<String, ?> release(UUID table, Path finalView) throws Exception {
        Seat seat = requireSeat(table);
        current = null;
        try (seat) {
            seat.drain();
            seat.handler.releaseSeat();
        }
        // The player URL is already revoked. Preserve exactly what that player saw,
        // after GAME_OVER published its last view and before the next join replaces it.
        if (seat.handler.gameEnded()) {
            var snapshot = Map.of("state", seat.handler.getGameState(),
                    "history", seat.handler.getGameHistory(null, null));
            Files.writeString(finalView, JSON.toJson(snapshot) + "\n", StandardOpenOption.CREATE_NEW);
        }
        return Map.of("released", true);
    }

    private McpServer.Reply play(String path, String body) {
        Seat seat;
        synchronized (this) {
            seat = current;
            if (seat == null || !seat.path.equals(path) || seat.handler.gameEnded()) {
                return new McpServer.Reply(410);
            }
            seat.calls.register();
        }
        try {
            return seat.mcp.dispatch(body, seat.handler, seat.log);
        } finally {
            seat.calls.arriveAndDeregister();
        }
    }

    /** A request admitted before revocation cannot follow the client to its next table. */
    private static final class Seat implements AutoCloseable {
        final UUID table;
        final BridgeCallbackHandler handler;
        final McpServer mcp;
        final McpCallLog log;
        final String path = "/mcp/" + UUID.randomUUID();
        final Phaser calls = new Phaser(1);

        Seat(UUID table, BridgeCallbackHandler handler, McpServer mcp, JsonObject join) throws IOException {
            this.mcp = mcp;
            this.table = table;
            this.handler = handler;
            log = new McpCallLog(Path.of(join.get("mcpLog").getAsString()),
                    UUID.fromString(join.get("gameId").getAsString()),
                    join.get("seat").getAsInt(), join.get("name").getAsString());
        }

        @Override
        public void close() throws IOException {
            log.close();
        }

        void drain() throws Exception {
            int phase = calls.arriveAndDeregister();
            calls.awaitAdvanceInterruptibly(phase, 20, TimeUnit.SECONDS);
        }
    }
}
