package mage.gameservice;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

import java.io.IOException;
import java.net.http.HttpTimeoutException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

/** One virtual thread owns all mutations of a table. Cancellation only signals that owner. */
final class LiveGame {
    interface Channel {
        CompletableFuture<JsonObject> call(String path, Object request, int timeoutSeconds);
    }

    record Seat(String name, String login, String endpoint) {}
    record View(UUID gameId, String status, String gameDir, UUID xmageGameId, List<Seat> seats,
                String winner, String error) {
        View failed(Throwable failure) {
            String message = error == null ? describe(failure) : error + ", cleanup failed: " + describe(failure);
            return new View(gameId, "failed", gameDir, xmageGameId, List.of(), null, message);
        }
    }

    static String describe(Throwable failure) {
        StringBuilder message = new StringBuilder(failure instanceof ExecutionException
                ? failure.getCause().toString() : failure.toString());
        for (Throwable other : failure.getSuppressed()) {
            message.append(", also: ").append(describe(other));
        }
        return message.toString();
    }

    private static final int CLEANUP_SECONDS = 30;
    final UUID id = UUID.randomUUID();
    final CompletableFuture<Void> ready = new CompletableFuture<>();
    final CompletableFuture<Void> done = new CompletableFuture<>();
    private final CompletableFuture<Void> stop = new CompletableFuture<>();
    private final GameRequest request;
    private final long deadline;
    private final Channel owner;
    private final List<? extends Channel> clients;
    private final List<String> logins = new ArrayList<>();
    private UUID tableId;
    private UUID xmageGameId;
    private volatile View view;
    private volatile JsonObject finalBoard;
    private volatile boolean reusable = true;

    LiveGame(GameRequest request, Channel owner, List<? extends Channel> clients) {
        this.request = request;
        this.owner = owner;
        this.clients = clients;
        this.deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(request.timeoutSeconds());
        this.view = snapshot("starting", List.of(), null, null);
    }

    View view() {
        return view;
    }

    // Deliberately exclude the control record's directory, logins and player URLs.
    JsonObject listing() {
        return listing(view);
    }

    private JsonObject listing(View observed) {
        var result = new JsonObject();
        result.addProperty("gameId", id.toString());
        result.addProperty("status", observed.status());
        var names = new JsonArray();
        request.match().getPlayers().forEach(p -> names.add(p.name));
        result.add("names", names);
        return result;
    }

    JsonObject watch() throws Exception {
        View observed = view;
        if (observed.status().equals("starting")) {
            return watchView(observed, null);
        }
        if (observed.status().equals("running")) {
            // This read belongs only to the viewer. Never join the game's deadline,
            // cancellation or slot retirement paths on a spectator's behalf.
            JsonObject reply = owner.call("/snapshot/" + tableId, null, 5).get();
            if (observed == view) {
                return watchView(observed, board(reply));
            }
        }
        // Release may have won the race. Never ask a reused owner for the old table.
        return watchView(view, finalBoard);
    }

    private JsonObject board(JsonObject reply) {
        JsonObject board = Objects.requireNonNull(reply.getAsJsonObject("state"), "Missing live state");
        // Chat is attributed to a warm login. Resolve it before publishing, without
        // rewriting the observer's log or sharing the mapping with the viewer.
        for (var row : board.getAsJsonArray("events")) {
            var event = row.getAsJsonObject();
            if (event.has("from")) {
                int seat = logins.indexOf(event.get("from").getAsString());
                if (seat >= 0) {
                    event.addProperty("from", request.match().getBridges().get(seat).name);
                }
            }
        }
        return board;
    }

    private JsonObject watchView(View observed, JsonObject board) {
        var result = listing(observed);
        result.addProperty("winner", observed.winner());
        result.addProperty("error", observed.error());
        if (board != null) {
            board.entrySet().forEach(field -> result.add(field.getKey(), field.getValue()));
        }
        return result;
    }

    boolean reusable() {
        return reusable;
    }

    void publish(View terminal) {
        view = terminal;
        ready.complete(null);
        done.complete(null);
    }

    void cancel() {
        stop.complete(null);
    }

    void fail(Throwable cause) {
        reusable = false;
        stop.completeExceptionally(cause);
    }

    private View snapshot(String status, List<Seat> seats, String winner, String error) {
        return new View(id, status, request.directory().toString(), xmageGameId, seats, winner, error);
    }

    private int remaining() throws TimeoutException {
        long nanos = deadline - System.nanoTime();
        if (nanos <= 0) {
            throw new TimeoutException("Game deadline exceeded");
        }
        return (int) Math.ceil(nanos / 1e9);
    }

    /** Capture the table and seat handles even if cancellation arrives during an allocating RPC. */
    private JsonObject allocate(Channel worker, String path, Object body) throws Exception {
        try {
            return worker.call(path, body, remaining()).get();
        } catch (ExecutionException failure) {
            // An absent reply leaves ownership uncertain. Never reuse that process.
            if (!(failure.getCause() instanceof Worker.Rejected)) {
                reusable = false;
            }
            throw failure;
        }
    }

    private JsonObject waitFor(Channel worker, String path, Object body) throws Exception {
        checkCancelled();
        int seconds = remaining();
        var result = worker.call(path, body, seconds);
        try {
            CompletableFuture.anyOf(result, stop).get(deadline - System.nanoTime(), TimeUnit.NANOSECONDS);
        } catch (TimeoutException timeout) {
            throw new TimeoutException("Game deadline exceeded during " + path);
        } catch (ExecutionException ex) {
            if (ex.getCause() instanceof HttpTimeoutException) {
                throw new TimeoutException("Game deadline exceeded during " + path);
            }
            throw ex;
        }
        checkCancelled();
        return result.get();
    }

    private void checkCancelled() throws Exception {
        if (stop.isDone()) {
            stop.get();
            throw new Cancelled();
        }
    }

    private static final class Cancelled extends Exception {}

    private Map<String, Object> table(int seconds) {
        return Map.of("tableId", tableId, "gameDir", request.directory().toString(), "timeout", seconds);
    }

    private void start() throws Exception {
        checkCancelled();
        tableId = UUID.fromString(allocate(owner, "/create-table", request.tableOptions(remaining()))
                .get("tableId").getAsString());
        var agents = request.match().getBridges();
        for (int i = 0; i < agents.size(); i++) {
            checkCancelled();
            var player = agents.get(i);
            var join = new JsonObject();
            join.addProperty("tableId", tableId.toString());
            join.addProperty("name", player.name);
            if (player.tools != null) {
                var tools = new JsonArray();
                player.tools.forEach(tools::add);
                join.add("tools", tools);
            }
            join.addProperty("deck", player.deck);
            join.addProperty("gameId", id.toString());
            join.addProperty("seat", i);
            join.addProperty("mcpLog", request.directory().resolve("seat-" + i + "-mcp.jsonl").toString());
            join.addProperty("bridgeLog", request.directory().resolve("seat-" + i + ".jsonl").toString());
            join.addProperty("errorLog", request.directory().resolve(player.name + "_errors.log").toString());
            if (player.maxInteractionsPerTurn != null) {
                join.addProperty("maxInteractionsPerTurn", player.maxInteractionsPerTurn);
            }
            var reply = allocate(clients.get(i), "/join", join);
            logins.add(reply.get("login").getAsString());
        }
        checkCancelled();
        JsonObject started = waitFor(owner, "/start-match", table(remaining()));
        var seats = new ArrayList<Seat>();
        if (agents.isEmpty()) {
            xmageGameId = UUID.fromString(started.get("gameId").getAsString());
        } else {
            for (int i = 0; i < agents.size(); i++) {
                var seat = waitFor(clients.get(i), "/ready", Map.of("tableId", tableId));
                UUID game = UUID.fromString(seat.get("gameId").getAsString());
                if (xmageGameId != null && !game.equals(xmageGameId)) {
                    throw new IllegalStateException("Seat game IDs disagree at table " + tableId);
                }
                xmageGameId = game;
                seats.add(new Seat(agents.get(i).name, logins.get(i), seat.get("endpoint").getAsString()));
            }
            waitFor(owner, "/watch", Map.of("tableId", tableId, "gameDir", request.directory().toString(),
                    "gameId", xmageGameId, "timeout", remaining()));
        }
        view = snapshot("running", List.copyOf(seats), null, null);
        ready.complete(null);
    }

    private void release() throws Exception {
        if (tableId == null) {
            return;
        }
        // Waking the game thread must precede draining blocked player tool calls.
        Exception failure = null;
        try {
            var finished = owner.call("/finish-game", table(CLEANUP_SECONDS), CLEANUP_SECONDS).get();
            if (finished.has("state")) {
                finalBoard = board(finished);
            }
        } catch (Exception ex) {
            failure = ex;
        }
        var releases = new ArrayList<CompletableFuture<JsonObject>>();
        for (int i = 0; i < logins.size(); i++) {
            Path finalView = request.directory().resolve("seat-" + i + "-final.json");
            releases.add(clients.get(i).call("/release",
                    Map.of("tableId", tableId, "finalView", finalView.toString()), CLEANUP_SECONDS));
        }
        for (var release : releases) {
            try {
                release.get();
            } catch (Exception ex) {
                if (failure == null) {
                    failure = ex;
                } else {
                    failure.addSuppressed(ex);
                }
            }
        }
        if (failure != null) {
            throw failure;
        }
    }

    private static JsonObject finalEvent(Path file, String expected) throws IOException {
        try (var lines = Files.lines(file)) {
            String last = lines.reduce((a, b) -> b).orElseThrow(() -> new IOException("Empty log " + file));
            JsonObject end = JsonParser.parseString(last).getAsJsonObject();
            if (!expected.equals(end.get("type").getAsString())) {
                throw new IOException("Missing " + expected + " at end of " + file);
            }
            return end;
        }
    }

    private View result() throws IOException {
        JsonObject end = finalEvent(request.directory().resolve("server_game_events.jsonl"), "game_end");
        if (end.has("error")) {
            return snapshot("failed", List.of(), null, end.get("error").getAsString());
        }
        if (end.has("cancelled") && end.get("cancelled").getAsBoolean()) {
            return snapshot("cancelled", List.of(), null, null);
        }
        finalEvent(request.directory().resolve("game_events.jsonl"), "game_over");
        var winner = end.get("winner");
        return snapshot("completed", List.of(), winner.isJsonNull() ? null : winner.getAsString(), null);
    }

    View run() {
        Exception failure = null;
        boolean cancelled = false;
        try {
            start();
            waitFor(owner, "/wait-for-game-end", table(remaining()));
        } catch (Cancelled requested) {
            cancelled = true;
        } catch (Exception ex) {
            failure = ex;
        }
        view = snapshot("closing", List.of(), null, null);
        try {
            release();
        } catch (Exception ex) {
            reusable = false;
            if (failure == null) {
                failure = ex;
            } else {
                failure.addSuppressed(ex);
            }
        }
        if (failure == null) {
            try {
                return cancelled ? snapshot("cancelled", List.of(), null, null) : result();
            } catch (Exception ex) {
                failure = ex;
            }
        }
        return view.failed(failure);
    }
}
