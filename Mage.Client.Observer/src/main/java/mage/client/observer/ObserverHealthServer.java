package mage.client.observer;

import com.google.gson.Gson;
import com.google.gson.JsonObject;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import com.sun.net.httpserver.HttpServer;
import mage.remote.WorkerControl;
import org.apache.log4j.Logger;

import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.Map;
import java.util.Objects;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

/** Loopback control channel for one keepAlive observer. */
final class ObserverHealthServer implements AutoCloseable {

    interface Tables {
        ObserverGame createTable(JsonObject request) throws Exception;
        void startMatch(UUID tableId);
        void watchTable(UUID tableId);
        void finishTable(ObserverGame game) throws Exception;
    }

    private static final Logger LOGGER = Logger.getLogger(ObserverHealthServer.class);
    private final HttpServer httpServer;
    private final Gson gson = new Gson();
    private final CountDownLatch commandsReady = new CountDownLatch(1);
    private final CountDownLatch lobbyReady = new CountDownLatch(1);
    private Tables tables;
    private volatile ObserverGame current;

    ObserverHealthServer() throws IOException {
        httpServer = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        // A blocked watch/end request must not prevent cancellation.
        httpServer.setExecutor(Thread::startVirtualThread);
        register("/wait-for-commands", exchange -> handleReady(exchange, commandsReady));
        register("/health", exchange -> handleReady(exchange, lobbyReady));
        if (Boolean.getBoolean("xmage.observer.managed")) {
            register("/snapshot/", this::handleSnapshot);
        }
        for (String path : new String[]{"/create-table", "/start-match", "/watch", "/wait-for-game-end", "/finish-game"}) {
            register(path, this::handleCommand);
        }
    }

    private void register(String path, HttpHandler handler) {
        httpServer.createContext(path, Boolean.getBoolean("xmage.observer.managed")
                ? WorkerControl.authenticated(handler) : handler);
    }

    public void start() {
        httpServer.start();
        LOGGER.info("Observer health server started on port " + httpServer.getAddress().getPort());
    }

    @Override
    public void close() {
        httpServer.stop(0);
    }

    int getPort() {
        return httpServer.getAddress().getPort();
    }

    synchronized void signalKeepAliveReady(Tables tables) {
        this.tables = Objects.requireNonNull(tables);
        commandsReady.countDown();
    }

    public void signalLobbyReady() {
        lobbyReady.countDown();
    }

    ObserverGame currentGame() {
        return current;
    }

    synchronized void finishCurrentTable() throws Exception {
        ObserverGame game = current;
        if (game != null) {
            current = null;
            game.cancel();
            tables.finishTable(game);
        }
    }

    private void handleReady(HttpExchange exchange, CountDownLatch latch) throws IOException {
        if (!"GET".equals(exchange.getRequestMethod())) {
            exchange.sendResponseHeaders(405, -1);
            exchange.close();
            return;
        }
        String query = exchange.getRequestURI().getQuery();
        try {
            if (query == null || !query.startsWith("timeout=")) {
                sendJson(exchange, 400, Map.of("error", "Expected timeout in seconds"));
                return;
            }
            int timeout = parseTimeout(query.substring("timeout=".length()));
            if (latch.await(timeout, TimeUnit.SECONDS)) {
                sendJson(exchange, 200, Map.of("status", "ready"));
            } else {
                sendJson(exchange, 408, Map.of("status", "timeout"));
            }
        } catch (NumberFormatException e) {
            sendJson(exchange, 400, Map.of("error", "Invalid timeout in seconds"));
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            sendJson(exchange, 500, Map.of("status", "interrupted"));
        }
    }

    private static int parseTimeout(String seconds) {
        int timeout = Integer.parseInt(seconds);
        if (timeout < 0) {
            throw new NumberFormatException("Negative timeout");
        }
        return timeout;
    }

    private void handleSnapshot(HttpExchange exchange) throws IOException {
        try (exchange) {
            if (!"GET".equals(exchange.getRequestMethod())) {
                exchange.sendResponseHeaders(405, -1);
                return;
            }
            // Capture the reference once. A late poll must never inspect a replacement table.
            ObserverGame game = current;
            if (game == null || !exchange.getRequestURI().getRawPath().equals("/snapshot/" + game.tableId)) {
                sendJson(exchange, 200, Map.of("released", true));
                return;
            }
            sendJson(exchange, 200, Map.of("state", game.snapshot().toJson(true)));
        }
    }

    private void handleCommand(HttpExchange exchange) throws IOException {
        if (!"POST".equals(exchange.getRequestMethod())) {
            exchange.sendResponseHeaders(405, -1);
            exchange.close();
            return;
        }
        String command = exchange.getRequestURI().getPath();
        ObserverGame game;
        try {
            String body = new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8);
            JsonObject req = gson.fromJson(body, JsonObject.class);
            int timeout = parseTimeout(req.get("timeout").getAsString());
            game = dispatch(command, req);
            // Wait outside the lifecycle lock so /finish-game can cancel a pending request.
            if (command.equals("/watch") || (command.equals("/start-match") && game.watchOnStart)) {
                game.watching.get(timeout, TimeUnit.SECONDS);
            } else if (command.equals("/wait-for-game-end")) {
                game.ended.get(timeout, TimeUnit.SECONDS);
            }
        } catch (NumberFormatException e) {
            sendJson(exchange, 400, Map.of("error", "Invalid number: " + e.getMessage()));
            return;
        } catch (TimeoutException e) {
            sendJson(exchange, 408, Map.of("error", "timeout"));
            return;
        } catch (ExecutionException e) {
            sendJson(exchange, 502, Map.of("error", e.getCause().toString()));
            return;
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            sendJson(exchange, 500, Map.of("error", "interrupted"));
            return;
        } catch (Exception e) {
            LOGGER.error("Observer command failed: " + command, e);
            sendJson(exchange, 500, Map.of("error", e.toString()));
            return;
        }
        UUID gameId = game.gameId;
        var result = new JsonObject();
        result.addProperty("tableId", game.tableId.toString());
        if (gameId != null) {
            result.addProperty("gameId", gameId.toString());
        }
        if (command.equals("/finish-game") && Boolean.getBoolean("xmage.observer.managed")
                && game.snapshot() != null) {
            result.add("state", game.snapshot().toJson(false));
        }
        sendJson(exchange, 200, result);
    }

    private synchronized ObserverGame dispatch(String command, JsonObject req) throws Exception {
        Path directory = Path.of(req.get("gameDir").getAsString());
        ObserverGame game = current;
        if (command.equals("/create-table")) {
            if (game != null) {
                throw new IllegalStateException("Previous table still owned: " + game.tableId);
            }
            current = tables.createTable(req);
            return current;
        }
        UUID tableId = UUID.fromString(req.get("tableId").getAsString());
        if (game == null || !game.tableId.equals(tableId) || !game.directory.equals(directory)) {
            throw new IllegalStateException("Not the current table: " + tableId + " in " + directory);
        }
        switch (command) {
            case "/start-match" -> {
                if (game.started) {
                    throw new IllegalStateException("Already started table " + tableId);
                }
                tables.startMatch(tableId);
                game.started = true;
            }
            case "/watch" -> {
                if (!game.started || game.watchOnStart || game.gameId != null) {
                    throw new IllegalStateException("Cannot watch table " + tableId + " in its current state");
                }
                game.gameId = UUID.fromString(req.get("gameId").getAsString());
                tables.watchTable(tableId);
            }
            case "/wait-for-game-end" -> {
                if (!game.watching.isDone() || game.watching.isCompletedExceptionally()) {
                    throw new IllegalStateException("Not watching table " + tableId);
                }
            }
            case "/finish-game" -> finishCurrentTable();
            default -> throw new IllegalArgumentException("Unknown observer command " + command);
        }
        return game;
    }

    private void sendJson(HttpExchange exchange, int status, Object response) throws IOException {
        byte[] bytes = gson.toJson(response).getBytes(StandardCharsets.UTF_8);
        exchange.getResponseHeaders().set("Content-Type", "application/json");
        exchange.sendResponseHeaders(status, bytes.length);
        try (OutputStream os = exchange.getResponseBody()) {
            os.write(bytes);
        }
    }
}
