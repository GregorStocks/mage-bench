package mage.gameservice;

import com.google.gson.Gson;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class LiveGameTest {
    @TempDir Path directory;

    private JsonObject request() throws IOException {
        Path deck = Files.createFile(directory.resolve("deck.dck"));
        return new Gson().toJsonTree(Map.of(
                "gameDir", directory.toString(), "gameType", "Two Player Duel",
                "deckType", "Constructed - Legacy", "skipInitShuffling", true,
                "matchTimeLimit", "NONE", "matchBufferTime", "NONE", "customStartLife", 0,
                "choosingPlayer", "Alpha", "timeoutSeconds", 60, "players", List.of(
                        Map.of("name", "Alpha", "type", "cpu", "ai", "COMPUTER_MAD",
                                "deck", deck.toString()),
                        Map.of("name", "Bravo", "type", "cpu", "ai", "COMPUTER_MONTE_CARLO",
                                "deck", deck.toString())))).getAsJsonObject();
    }

    private static CompletableFuture<JsonObject> reply(String key) {
        JsonObject body = new JsonObject();
        body.addProperty(key, UUID.randomUUID().toString());
        return CompletableFuture.completedFuture(body);
    }

    @Test
    void firstPlayerMustBeAnActualSeatAndReplacesTheToss() throws IOException {
        var body = request();
        body.addProperty("startingPlayer", "Bravo");
        assertThatThrownBy(() -> GameRequest.parse(body, 0)).hasMessageContaining("both");
        body.addProperty("choosingPlayer", "");
        assertThat(GameRequest.parse(body, 0).match().getStartingPlayer()).isEqualTo("Bravo");
        body.addProperty("startingPlayer", "Nobody");
        assertThatThrownBy(() -> GameRequest.parse(body, 0)).hasMessageContaining("startingPlayer");
    }

    @Test
    void rejectsNullMatchRulesAndNegativeStartingLife() throws IOException {
        var body = request();
        for (String rule : List.of("matchTimeLimit", "matchBufferTime", "customStartLife")) {
            var invalid = body.deepCopy();
            invalid.add(rule, null);
            assertThatThrownBy(() -> GameRequest.parse(invalid, 0))
                    .isInstanceOf(IllegalArgumentException.class).hasMessageContaining(rule);
        }
        body.addProperty("customStartLife", -1);
        assertThatThrownBy(() -> GameRequest.parse(body, 0)).hasMessageContaining("customStartLife");
    }

    @Test
    void requiresAnExplicitSupportedEngineForEachCpuOnly() throws IOException {
        var body = request();
        var players = GameRequest.parse(body, 0).match().getPlayers();
        assertThat(players.getFirst().getPlayerType().name()).isEqualTo("COMPUTER_MAD");
        assertThat(players.getLast().getPlayerType().name()).isEqualTo("COMPUTER_MONTE_CARLO");
        var seat = body.getAsJsonArray("players").get(0).getAsJsonObject();
        seat.remove("ai");
        assertThatThrownBy(() -> GameRequest.parse(body, 0)).hasMessageContaining("Invalid AI for Alpha");
        for (var invalid : List.of("", "HUMAN", "other")) {
            seat.addProperty("ai", invalid);
            assertThatThrownBy(() -> GameRequest.parse(body, 0))
                    .hasMessageContaining("COMPUTER_MAD or COMPUTER_MONTE_CARLO");
        }
        seat.addProperty("type", "agent");
        seat.addProperty("ai", "COMPUTER_MAD");
        assertThatThrownBy(() -> GameRequest.parse(body, 1)).hasMessageContaining("Invalid AI for Alpha");
    }

    @Test
    void toolRestrictionsMustBeValidBeforeJoiningATable() throws IOException {
        var body = request();
        var player = body.getAsJsonArray("players").get(0).getAsJsonObject();
        player.add("tools", new Gson().toJsonTree(List.of("pass_priority")));
        assertThatThrownBy(() -> GameRequest.parse(body, 1)).hasMessageContaining("Invalid game tools");
        player.addProperty("type", "agent");
        player.remove("ai");
        for (var invalid : List.of(List.of(), List.of("join_table"), List.of("concede", "concede"))) {
            player.add("tools", new Gson().toJsonTree(invalid));
            assertThatThrownBy(() -> GameRequest.parse(body, 1)).hasMessageContaining("Invalid game tools");
        }
        player.add("tools", null);
        assertThatThrownBy(() -> GameRequest.parse(body, 1)).hasMessageContaining("Invalid game tools");
    }

    @Test
    void matchRulesAndSeatLimitsAreValidatedBeforeAdmission() throws IOException {
        var body = request();
        body.addProperty("matchTimeLimit", "MIN__60");
        body.addProperty("matchBufferTime", "SEC__10");
        body.addProperty("customStartLife", 8);
        var seat = body.getAsJsonArray("players").get(0).getAsJsonObject();
        seat.addProperty("type", "pilot");
        seat.remove("ai");
        seat.addProperty("maxInteractionsPerTurn", 12);
        var match = GameRequest.parse(body, 1);
        assertThat(match.tableOptions(10)).containsEntry("matchTimeLimit", "MIN__60")
                .containsEntry("matchBufferTime", "SEC__10").containsEntry("customStartLife", 8);
        assertThat(match.match().getBridges().getFirst().maxInteractionsPerTurn).isEqualTo(12);
        seat.addProperty("name", "../outside");
        assertThatThrownBy(() -> GameRequest.parse(body, 1)).hasMessageContaining("player name");
        seat.addProperty("name", "Alpha");
        seat.addProperty("maxInteractionsPerTurn", 0);
        assertThatThrownBy(() -> GameRequest.parse(body, 1)).hasMessageContaining("maxInteractionsPerTurn");
        seat.remove("maxInteractionsPerTurn");
        body.addProperty("matchBufferTime", "BAD");
        assertThatThrownBy(() -> GameRequest.parse(body, 1)).hasMessageContaining("BAD");
    }

    @Test
    void engineErrorTakesPrecedenceOverResultAndIsReadAfterRelease() throws Exception {
        LiveGame game = new LiveGame(GameRequest.parse(request(), 0), (path, body, timeout) -> switch (path) {
            case "/create-table" -> reply("tableId");
            case "/start-match" -> reply("gameId");
            case "/wait-for-game-end" -> CompletableFuture.completedFuture(new JsonObject());
            case "/finish-game" -> {
                try {
                    Files.writeString(directory.resolve("server_game_events.jsonl"),
                            """
                            {"type":"game_end","winner":null,"error":"critical test failure"}
                            """);
                } catch (IOException failure) {
                    yield CompletableFuture.failedFuture(failure);
                }
                yield CompletableFuture.completedFuture(new JsonObject());
            }
            default -> throw new AssertionError(path);
        }, List.of());

        var terminal = game.run();
        assertThat(terminal.status()).isEqualTo("failed");
        assertThat(terminal.error()).isEqualTo("critical test failure");
        assertThat(terminal.winner()).isNull();
        assertThat(game.reusable()).isTrue();
    }

    @Test
    void cancellationWhileCreatingStillReleasesTheAllocatedTable() throws Exception {
        var creating = new CompletableFuture<Void>();
        var created = new CompletableFuture<JsonObject>();
        var closing = new CompletableFuture<Void>();
        var closed = new CompletableFuture<JsonObject>();
        LiveGame game = new LiveGame(GameRequest.parse(request(), 0), (path, body, timeout) -> switch (path) {
            case "/create-table" -> {
                creating.complete(null);
                yield created;
            }
            case "/finish-game" -> {
                closing.complete(null);
                yield closed;
            }
            default -> throw new AssertionError(path);
        }, List.of());
        var result = CompletableFuture.supplyAsync(game::run, Thread::startVirtualThread);
        creating.get(5, TimeUnit.SECONDS);
        assertThat(game.watch().get("status").getAsString()).isEqualTo("starting");
        assertThat(game.watch().has("players")).isFalse();
        game.cancel();
        created.complete(reply("tableId").join());
        closing.get(5, TimeUnit.SECONDS);
        assertThat(game.view().status()).isEqualTo("closing");
        assertThat(game.watch().get("status").getAsString()).isEqualTo("closing");
        assertThat(game.ready).isNotDone();
        assertThat(result).isNotDone();
        closed.complete(new JsonObject());
        assertThat(result.get(5, TimeUnit.SECONDS).status()).isEqualTo("cancelled");
        assertThat(game.reusable()).isTrue();
    }

    @Test
    void slowOrFailedWatchCannotCancelOrDelayRelease() throws Exception {
        var reading = new CompletableFuture<Void>();
        var delayed = new CompletableFuture<JsonObject>();
        var finished = new JsonObject();
        var state = new JsonObject();
        state.addProperty("gameSeq", 7);
        state.add("events", new JsonArray());
        finished.add("state", state);
        LiveGame game = new LiveGame(GameRequest.parse(request(), 0), (path, body, timeout) -> {
            if (path.startsWith("/snapshot/")) {
                if (!reading.complete(null)) {
                    return CompletableFuture.failedFuture(new IOException("lost viewer connection"));
                }
                return delayed;
            }
            return switch (path) {
                case "/create-table" -> reply("tableId");
                case "/start-match" -> reply("gameId");
                case "/wait-for-game-end" -> new CompletableFuture<>();
                case "/finish-game" -> CompletableFuture.completedFuture(finished);
                default -> throw new AssertionError(path);
            };
        }, List.of());
        var owner = CompletableFuture.runAsync(() -> game.publish(game.run()), Thread::startVirtualThread);
        game.ready.get(5, TimeUnit.SECONDS);
        try (var readers = Executors.newVirtualThreadPerTaskExecutor()) {
            var slow = readers.submit(game::watch);
            try {
                reading.get(5, TimeUnit.SECONDS);
                assertThatThrownBy(game::watch).hasRootCauseMessage("lost viewer connection");
                assertThat(game.view().status()).isEqualTo("running");
                game.cancel();
                owner.get(5, TimeUnit.SECONDS);
                assertThat(game.reusable()).isTrue();
                assertThat(game.watch().get("gameSeq").getAsInt()).isEqualTo(7);
            } finally {
                delayed.complete(new Gson().toJsonTree(Map.of("released", true)).getAsJsonObject());
            }
            assertThat(slow.get(5, TimeUnit.SECONDS)).isEqualTo(game.watch());
            assertThat(game.watch().get("status").getAsString()).isEqualTo("cancelled");
        }
    }

    @Test
    void expiredGameClosesItsTableAndIgnoresLateCompletion() throws Exception {
        JsonObject input = request();
        input.addProperty("timeoutSeconds", 1);
        var end = new CompletableFuture<JsonObject>();
        var closed = new CompletableFuture<Void>();
        LiveGame game = new LiveGame(GameRequest.parse(input, 0), (path, body, timeout) -> switch (path) {
            case "/create-table" -> reply("tableId");
            case "/start-match" -> reply("gameId");
            case "/wait-for-game-end" -> end;
            case "/finish-game" -> {
                closed.complete(null);
                yield CompletableFuture.completedFuture(new JsonObject());
            }
            default -> throw new AssertionError(path);
        }, List.of());
        game.publish(game.run());
        assertThat(closed).isDone();
        end.complete(new JsonObject());
        assertThat(game.view().status()).isEqualTo("failed");
        assertThat(game.view().error()).contains("deadline exceeded");
        assertThat(game.view().winner()).isNull();
        assertThat(game.reusable()).isTrue();
    }

    @Test
    void uncertainCleanupRetiresTheSlotAndPreservesBothErrors() throws Exception {
        LiveGame game = new LiveGame(GameRequest.parse(request(), 0), (path, body, timeout) -> switch (path) {
            case "/create-table" -> reply("tableId");
            case "/start-match" -> CompletableFuture.failedFuture(new Worker.Rejected("start rejected"));
            case "/finish-game" -> CompletableFuture.failedFuture(new IOException("lost finish response"));
            default -> throw new AssertionError(path);
        }, List.of());
        var terminal = game.run();
        assertThat(terminal.status()).isEqualTo("failed");
        assertThat(terminal.error()).contains("start rejected", "lost finish response");
        assertThat(game.reusable()).isFalse();
    }

    @Test
    void invalidSeatAndDeadlineAreRejectedBeforeAllocation() throws Exception {
        var body = request();
        body.addProperty("winsNeeded", 2);
        assertThatThrownBy(() -> GameRequest.parse(body, 1)).hasMessageContaining("single-game");
        body.addProperty("winsNeeded", 1);
        var seat = body.getAsJsonArray("players").get(1).getAsJsonObject();
        seat.addProperty("ai", "COMPUTER_DRAFT_BOT");
        assertThatThrownBy(() -> GameRequest.parse(body, 1)).hasMessageContaining("Invalid AI");
        seat.remove("ai");
        seat.addProperty("name", "ALPHA");
        assertThatThrownBy(() -> GameRequest.parse(body, 1)).hasMessageContaining("Duplicate player");
        seat.addProperty("name", "Bravo");
        seat.addProperty("type", "agent");
        assertThatThrownBy(() -> GameRequest.parse(body, 0)).hasMessageContaining("Too many agent seats");
        body.addProperty("timeoutSeconds", 0);
        assertThatThrownBy(() -> GameRequest.parse(body, 1)).hasMessageContaining("timeoutSeconds");
    }
}
