package mage.gameservice;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonParseException;
import com.google.gson.JsonParser;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileAlreadyExistsException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

/** Operator API. A player is given only its own MCP URL, never this credential. */
final class ControlApi implements AutoCloseable {
    private static final Gson JSON = new GsonBuilder().serializeNulls().create();
    private final HttpServer server;
    private final GamePool pool;
    private final String token = UUID.randomUUID().toString();
    private final String watchToken = UUID.randomUUID().toString();
    private String watchCommand;
    final CompletableFuture<Void> shutdown = new CompletableFuture<>();

    ControlApi(GamePool pool) throws IOException {
        this.pool = pool;
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.setExecutor(Thread::startVirtualThread);
        server.createContext("/", this::handle);
    }

    void start(Path root) throws IOException {
        watchCommand = "uv run mage-watch '" + root.toString().replace("'", "'\\''") + "'";
        server.start();
        String url = "http://127.0.0.1:" + server.getAddress().getPort();
        publish(root, "watch.json", url, watchToken);
        publish(root, "service.json", url, token);
        System.out.println("Game service ready at " + url + " (credentials in " + root.resolve("service.json") + ")");
        System.out.println("List games: " + watchCommand);
    }

    private static void publish(Path root, String name, String url, String token) throws IOException {
        Path file = Files.createTempFile(root, "service", ".tmp");
        Files.writeString(file, JSON.toJson(Map.of("url", url, "token", token)) + "\n");
        Files.move(file, root.resolve(name), StandardCopyOption.ATOMIC_MOVE);
    }

    private record Reply(int code, Object body) {}

    private void handle(HttpExchange exchange) throws IOException {
        try (exchange) {
            String path = exchange.getRequestURI().getRawPath();
            boolean watching = "/watch".equals(path) || path.startsWith("/watch/");
            String credential = watching ? watchToken : token;
            if (!("Bearer " + credential).equals(exchange.getRequestHeaders().getFirst("Authorization"))
                    || (watching && !"GET".equals(exchange.getRequestMethod()))) {
                exchange.sendResponseHeaders(403, -1);
                return;
            }
            boolean stopping = "POST".equals(exchange.getRequestMethod()) && "/shutdown".equals(path);
            try {
                Reply reply;
                try {
                    if (stopping) {
                        pool.close();
                        reply = new Reply(200, Map.of("status", "stopped"));
                    } else if (watching) {
                        reply = watch(path);
                    } else {
                        reply = route(exchange);
                    }
                } catch (IllegalArgumentException | JsonParseException | FileAlreadyExistsException invalid) {
                    reply = new Reply(400, Map.of("error", invalid.toString()));
                } catch (GamePool.Busy busy) {
                    reply = new Reply(409, Map.of("error", busy.getMessage()));
                } catch (Exception failure) {
                    reply = new Reply(500, Map.of("error", LiveGame.describe(failure)));
                }
                byte[] response = JSON.toJson(reply.body).getBytes(StandardCharsets.UTF_8);
                exchange.getResponseHeaders().set("Content-Type", "application/json");
                exchange.getResponseHeaders().set("Cache-Control", "no-store");
                exchange.sendResponseHeaders(reply.code, response.length);
                exchange.getResponseBody().write(response);
                exchange.getResponseBody().close();
            } finally {
                if (stopping) {
                    shutdown.complete(null);
                }
            }
        }
    }

    private Reply watch(String path) throws Exception {
        if ("/watch".equals(path)) {
            return new Reply(200, pool.active(LiveGame::listing));
        }
        String[] parts = path.split("/", -1);
        if (parts.length == 5 && "api".equals(parts[3]) && "state".equals(parts[4])) {
            LiveGame game = pool.find(UUID.fromString(parts[2]));
            if (game != null) {
                return new Reply(200, game.watch());
            }
        }
        return new Reply(404, Map.of("error", "Unknown game or watch operation"));
    }

    private Reply route(HttpExchange exchange) throws Exception {
        String path = exchange.getRequestURI().getRawPath();
        String method = exchange.getRequestMethod();
        if ("/games".equals(path)) {
            if ("GET".equals(method)) {
                return new Reply(200, pool.active(LiveGame::view));
            }
            if ("POST".equals(method)) {
                String text = new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8);
                var body = JsonParser.parseString(text);
                if (!body.isJsonObject()) {
                    throw new IllegalArgumentException("Expected a game request object");
                }
                LiveGame game = pool.create(GameRequest.parse(body.getAsJsonObject(), pool.agentsPerTable));
                String command = watchCommand + " " + game.id;
                System.out.println("Watch game: " + command);
                game.ready.get();
                var started = JSON.toJsonTree(game.view()).getAsJsonObject();
                started.addProperty("watchCommand", command);
                return new Reply(201, started);
            }
        }
        var missing = new Reply(404, Map.of("error", "Unknown game or operation"));
        String[] parts = path.split("/", -1);
        if ((parts.length != 3 && parts.length != 4) || !"games".equals(parts[1])) {
            return missing;
        }
        LiveGame game = pool.find(UUID.fromString(parts[2]));
        if (game == null) {
            return missing;
        }
        if (parts.length == 4) {
            if (!"GET".equals(method) || !"await".equals(parts[3])) {
                return missing;
            }
            String query = exchange.getRequestURI().getRawQuery();
            if (query == null || !query.startsWith("timeout=")) {
                throw new IllegalArgumentException("Expected timeout in seconds");
            }
            int timeout = Integer.parseInt(query.substring("timeout=".length()));
            if (timeout < 0) {
                throw new IllegalArgumentException("Negative timeout");
            }
            try {
                game.done.get(timeout, TimeUnit.SECONDS);
            } catch (TimeoutException pending) {
                return new Reply(202, game.view());
            }
        } else if ("DELETE".equals(method)) {
            game.cancel();
            game.done.get();
        } else if (!"GET".equals(method)) {
            return missing;
        }
        return new Reply(200, game.view());
    }

    @Override
    public void close() {
        server.stop(0);
    }
}
