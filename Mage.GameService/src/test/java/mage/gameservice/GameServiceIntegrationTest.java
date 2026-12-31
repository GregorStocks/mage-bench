package mage.gameservice;

import com.google.gson.Gson;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.net.Socket;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import java.util.function.Predicate;

import static org.assertj.core.api.Assertions.assertThat;

/** Real Java clients and XMage, without Python, a display or a pre-existing server. */
class GameServiceIntegrationTest {
    private static final Gson JSON = new Gson();
    private static final Path ROOT = Path.of("..").toAbsolutePath().normalize();
    private static final Path DECKS = ROOT.resolve("tests/decks");
    private static final String FILLER = DECKS.resolve("filler_opponent.dck").toString();

    @TempDir Path work;
    private Process service;
    private final HttpClient http = HttpClient.newBuilder().version(HttpClient.Version.HTTP_1_1).build();
    private String url;
    private String auth;
    private String watchAuth;

    @Test
    @Timeout(value = 6, unit = TimeUnit.MINUTES)
    void warmClientsRunIsolatedTablesAndShutDownWithActivePlayers() throws Exception {
        start(2);
        List<ProcessHandle> workers = service.children().toList();
        assertThat(workers).hasSize(7);
        Path catalog = work.resolve("runtime/server/db/cards.h2.mv.db");
        assertThat(work.resolve("runtime/server/cards.zip")).doesNotExist();
        for (String client : List.of("owner_0", "seat_0_0", "seat_0_1")) {
            Path copy = work.resolve("runtime/" + client + "/db/cards.h2.mv.db");
            assertThat(copy).isNotEmptyFile();
            assertThat(Files.isSameFile(catalog, copy)).isFalse();
        }
        assertThat(send("GET", url + "/games", null, null).get().statusCode()).isEqualTo(403);
        checkWatchAccess();
        for (String rule : List.of("matchTimeLimit", "matchBufferTime", "customStartLife")) {
            var missing = game("incomplete", "cpu");
            missing.remove(rule);
            assertThat(control("POST", "/games", missing, 400)).contains(rule);
            assertThat(work.resolve("incomplete")).doesNotExist();
        }
        cpuDuel("cpu1");
        var shortGame = game("short", "cpu");
        shortGame.addProperty("customStartLife", 8);
        shortGame.addProperty("matchTimeLimit", "MIN__60");
        var terminal = completed(view(control("POST", "/games", shortGame, 201)));
        assertThat(lastEvent(terminal, "server_game_events.jsonl", "game_end")
                .getAsJsonObject("life_totals").get("Alpha").getAsInt()).isEqualTo(8);
        cpuDuel("cpu2");

        // Neither table needs to wait for a decision at the other one.
        var starting = create("first");
        var second = running(create("second").get());
        var first = running(starting.get());
        assertThat(first.xmageGameId()).isNotEqualTo(second.xmageGameId());
        assertThat(first.seats()).doesNotContainAnyElementsOf(second.seats());
        assertThat(JsonParser.parseString(control("GET", "/games", null, 200)).getAsJsonArray().size()).isEqualTo(2);
        control("POST", "/games", game("busy", "agent"), 409);
        assertThat(work.resolve("busy")).doesNotExist();
        assertThat(control("GET", path(first) + "/await?timeout=0", null, 202)).contains("running");
        checkSeatAccess(first);
        checkWatchTables(first, second);
        prompt(first);
        prompt(second);
        String oldUrl = first.seats().getFirst().endpoint();
        cancelWithBlockedCall(first);
        var stoppedBoard = watch(first);
        assertThat(stoppedBoard.get("status").getAsString()).isEqualTo("cancelled");
        assertThat(stoppedBoard.get("winner").isJsonNull()).isTrue();
        // A failed second join must release the first seat, keeping the other table alive.
        Path badDeck = Files.writeString(work.resolve("invalid.dck"), "invalid deck line\n");
        JsonObject invalid = game("broken", "agent");
        invalid.getAsJsonArray("players").get(1).getAsJsonObject().addProperty("deck", badDeck.toString());
        var failed = view(control("POST", "/games", invalid, 201));
        assertThat(failed.status()).isEqualTo("failed");
        assertThat(failed.error()).contains("/join");
        assertThat(failed.winner()).isNull();
        assertThat(failed.seats()).isEmpty();
        assertThat(watch(failed).get("error").getAsString()).contains("/join");
        assertThat(watch(failed).has("players")).isFalse();
        assertThat(work.resolve("broken/seat-0-final.json")).doesNotExist();

        var limited = game("limited", "agent");
        limited.getAsJsonArray("players").get(0).getAsJsonObject().addProperty("maxInteractionsPerTurn", 5);
        var allowed = List.of("pass_priority", "choose_action", "get_action_choices");
        limited.getAsJsonArray("players").get(0).getAsJsonObject().add("tools", JSON.toJsonTree(allowed));
        var shortLimit = running(send("POST", url + "/games", auth, limited).get());
        String limitedUrl = shortLimit.seats().getFirst().endpoint();
        var tools = rpc(limitedUrl, "tools/list").getAsJsonArray("tools");
        assertThat(tools.asList()).extracting(t -> t.getAsJsonObject().get("name").getAsString())
                .containsExactlyInAnyOrderElementsOf(allowed);
        assertThat(tool(limitedUrl, " concede", Map.of()).get().body()).contains("Unknown tool");
        assertThat(rpc(limitedUrl, "magebench/seatStatus").get("phase").getAsString()).isEqualTo("initializing");
        String waiting = shortLimit.seats().getLast().endpoint();
        rpc(waiting, "initialize");
        assertThat(rpc(waiting, "magebench/seatStatus").get("phase").getAsString()).isEqualTo("waiting");
        assertThat(sixthInteraction(shortLimit).get("action_taken").getAsString())
                .isEqualTo("auto_passed_loop_detected");
        control("DELETE", path(shortLimit), null, 200);
        var recorded = mcpCalls(shortLimit);
        assertThat(recorded).extracting(row -> row.get("tool").getAsString())
                .containsExactly(" concede", "pass_priority", "get_action_choices", "choose_action",
                        "choose_action", "choose_action", "choose_action", "choose_action");
        assertThat(recorded.getFirst().getAsJsonObject("rpc_error").get("code").getAsInt()).isEqualTo(-32603);
        assertThat(recorded.get(1).get("text").getAsString()).contains("Select a starting player");
        assertThat(recorded.get(3).getAsJsonObject("result").get("action_pending").getAsBoolean()).isTrue();
        for (var failure : recorded.subList(4, 7)) {
            assertThat(failure.getAsJsonObject("arguments").get("choice").getAsString()).isEqualTo("9");
            assertThat(failure.getAsJsonObject("result").get("success").getAsBoolean()).isFalse();
        }
        assertThat(work.resolve("limited/seat-1-mcp.jsonl")).isEmptyFile();

        var next = running(create("next").get());
        String nextUrl = next.seats().getFirst().endpoint();
        checkSeatAccess(next);
        assertThat(rpc(nextUrl, "magebench/seatStatus").get("phase").getAsString()).isEqualTo("initializing");
        assertThat(URI.create(nextUrl).getPort()).isEqualTo(URI.create(oldUrl).getPort());
        assertThat(nextUrl).isNotEqualTo(oldUrl);
        assertThat(tool(oldUrl, "concede", Map.of()).get().statusCode()).isEqualTo(410);
        assertThat(next.seats().getFirst().login()).isEqualTo(shortLimit.seats().getFirst().login());
        // The same worker must restore the normal limit for a new seat.
        assertThat(sixthInteraction(next).get("success").getAsBoolean()).isFalse();
        finishOtherTable(second);
        assertThat(watch(first)).isEqualTo(stoppedBoard);
        assertThat(watch(next).toString()).doesNotContain("other table only");
        assertThat(view(control("GET", path(next), null, 200)).status()).isEqualTo("running");
        assertThat(work.resolve("next/game_events.jsonl")).content().doesNotContain("other table only");
        var last = running(create("last").get());
        assertThat(service.children().map(ProcessHandle::pid).sorted().toList())
                .isEqualTo(workers.stream().map(ProcessHandle::pid).sorted().toList());
        control("POST", "/shutdown", null, 200);
        assertThat(service.waitFor(40, TimeUnit.SECONDS)).isTrue();
        assertThat(service.exitValue()).isZero();
        assertThat(workers).noneMatch(ProcessHandle::isAlive);
        assertThat(catalog).doesNotExist();
        assertThat(work.resolve("runtime/seat_0_0/db/cards.h2.mv.db")).doesNotExist();
        assertThat(mcpCalls(shortLimit)).isEqualTo(recorded);
        assertThat(mcpCalls(next)).hasSize(11); // Four denied calls, then the seven game calls.
        for (var stopped : List.of(next, last)) {
            assertCancelledLog(stopped);
        }
    }

    @Test
    @Timeout(value = 6, unit = TimeUnit.MINUTES)
    void lostBridgeFailsItsGameOnceAndLeavesAnotherSlotUsable() throws Exception {
        start(1);
        var mixed = game("interrupted", "agent");
        var cpu = mixed.getAsJsonArray("players").get(1).getAsJsonObject();
        cpu.addProperty("type", "cpu");
        cpu.addProperty("ai", "COMPUTER_MAD");
        var interrupted = view(control("POST", "/games", mixed, 201));
        assertThat(interrupted.status()).as(interrupted.toString()).isEqualTo("running");
        prompt(interrupted);

        var seat = interrupted.seats().getFirst();
        long pid = Long.parseLong(Files.readString(work.resolve("runtime/" + seat.login() + "/pid")).trim());
        var child = service.children().filter(p -> p.pid() == pid).findFirst().orElseThrow();
        assertThat(child.destroyForcibly()).isTrue();
        var result = view(control("GET", path(interrupted) + "/await?timeout=90", null, 200));
        assertThat(result.status()).as(result.toString()).isEqualTo("failed");
        assertThat(result.winner()).isNull();
        assertThat(result.error()).contains(Long.toString(pid));
        var failure = watch(interrupted);
        assertThat(failure.get("status").getAsString()).isEqualTo("failed");
        assertThat(failure.get("error").getAsString()).contains(Long.toString(pid));

        cpuDuel("surviving");
        control("POST", "/shutdown", null, 200);
        assertThat(service.waitFor(40, TimeUnit.SECONDS)).isTrue();
        assertThat(service.exitValue()).isZero();
    }

    private void start(int agentsPerTable) throws Exception {
        var builder = new ProcessBuilder(Path.of(System.getProperty("java.home"), "bin", "java").toString(),
                "-Dxmage.sets.allowed=9ED,M10,KLD", "-cp", System.getProperty("surefire.test.class.path"),
                GameServiceMain.class.getName(), work.resolve("runtime").toString(), "2", Integer.toString(agentsPerTable));
        builder.environment().remove("DISPLAY");
        builder.environment().remove("WAYLAND_DISPLAY");
        service = builder.directory(ROOT.toFile()).redirectErrorStream(true)
                .redirectOutput(work.resolve("service.log").toFile()).start();
        Path file = work.resolve("runtime/service.json");
        long deadline = System.nanoTime() + TimeUnit.MINUTES.toNanos(3);
        while (!Files.exists(file)) {
            if (service.waitFor(50, TimeUnit.MILLISECONDS) || System.nanoTime() > deadline) {
                throw new AssertionError("Service did not start: " + Files.readString(work.resolve("service.log")));
            }
        }
        var credentials = JsonParser.parseString(Files.readString(file)).getAsJsonObject();
        url = credentials.get("url").getAsString();
        auth = "Bearer " + credentials.get("token").getAsString();
        var watch = JsonParser.parseString(Files.readString(file.resolveSibling("watch.json"))).getAsJsonObject();
        assertThat(watch.get("url").getAsString()).isEqualTo(url);
        watchAuth = "Bearer " + watch.get("token").getAsString();
        assertThat(watchAuth).isNotEqualTo(auth);
    }

    @AfterEach
    void cleanup() throws Exception {
        if (service != null && service.isAlive()) {
            List<ProcessHandle> workers = service.children().toList();
            service.destroy();
            if (!service.waitFor(60, TimeUnit.SECONDS)) {
                service.destroyForcibly().waitFor();
            }
            workers.stream().filter(ProcessHandle::isAlive).forEach(ProcessHandle::destroyForcibly);
        }
        http.close();
    }

    private JsonObject game(String name, String type) {
        String deck = type.equals("cpu") ? DECKS.resolve("two_savannah_lions.dck").toString() : FILLER;
        var body = JSON.toJsonTree(Map.of("gameDir", work.resolve(name).toString(), "gameType", "Two Player Duel",
                "deckType", "Constructed - Legacy", "choosingPlayer", "Alpha", "skipInitShuffling", true,
                "matchTimeLimit", "NONE", "matchBufferTime", "NONE", "customStartLife", 0,
                "timeoutSeconds", 150, "players", List.of(
                        Map.of("name", "Alpha", "type", type, "deck", deck),
                        Map.of("name", "Bravo", "type", type, "deck", FILLER)))).getAsJsonObject();
        if (type.equals("cpu")) {
            for (var player : body.getAsJsonArray("players")) {
                player.getAsJsonObject().addProperty("ai", "COMPUTER_MAD");
            }
        }
        return body;
    }

    private void cpuDuel(String name) throws Exception {
        var created = view(control("POST", "/games", game(name, "cpu"), 201));
        assertThat(created.seats()).isEmpty();
        var terminal = completed(created);
        assertThat(terminal.winner()).isEqualTo("Alpha");
        var end = lastEvent(terminal, "server_game_events.jsonl", "game_end");
        assertThat(end.get("winner").getAsString()).isEqualTo(terminal.winner());
        assertThat(end.get("seq").getAsInt()).isEqualTo(400);
        lastEvent(terminal, "game_events.jsonl", "game_over");
        var board = watch(terminal);
        assertThat(board.get("winner").getAsString()).isEqualTo("Alpha");
        assertThat(board.get("status").getAsString()).isEqualTo("completed");
        assertThat(board.getAsJsonArray("players").get(0).getAsJsonObject().getAsJsonArray("battlefield"))
                .anyMatch(card -> card.getAsJsonObject().get("name").getAsString().equals("Savannah Lions"));
        assertThat(board.getAsJsonArray("events")).hasSize(24);
    }

    private void checkWatchAccess() throws Exception {
        assertThat(send("GET", url + "/watch", null, null).get().statusCode()).isEqualTo(403);
        assertThat(send("GET", url + "/watch", auth, null).get().statusCode()).isEqualTo(403);
        assertThat(send("GET", url + "/games", watchAuth, null).get().statusCode()).isEqualTo(403);
        assertThat(send("POST", url + "/shutdown", watchAuth, null).get().statusCode()).isEqualTo(403);
        assertThat(send("GET", url + "/watch", watchAuth, null).get().body()).isEqualTo("[]");
        assertThat(send("GET", url + "/watch/" + UUID.randomUUID() + "/api/state", watchAuth, null)
                .get().statusCode()).isEqualTo(404);
    }

    private JsonObject watch(LiveGame.View game) throws Exception {
        var response = send("GET", url + "/watch/" + game.gameId() + "/api/state", watchAuth, null).get();
        assertThat(response.statusCode()).as(response.body()).isEqualTo(200);
        assertThat(response.body()).doesNotContain("\"endpoint\"", "\"seats\"", "\"gameDir\"", "\"watchCommand\"");
        var state = JsonParser.parseString(response.body()).getAsJsonObject();
        assertThat(state.get("gameId").getAsString()).isEqualTo(game.gameId().toString());
        return state;
    }

    private JsonObject waitForBoard(LiveGame.View game, Predicate<JsonObject> ready) throws Exception {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(15);
        while (true) {
            var board = watch(game);
            if (ready.test(board)) {
                return board;
            }
            assertThat(System.nanoTime()).as(board.toString()).isLessThan(deadline);
            Thread.sleep(20);
        }
    }

    private void checkWatchTables(LiveGame.View first, LiveGame.View second) throws Exception {
        var list = send("GET", url + "/watch", watchAuth, null).get();
        assertThat(list.body()).contains(first.gameId().toString(), second.gameId().toString(), "Alpha", "Bravo")
                .doesNotContain("endpoint", "seats", "gameDir", "watchCommand");
        assertThat(send("DELETE", url + path(first), watchAuth, null).get().statusCode()).isEqualTo(403);
        assertThat(send("DELETE", url + "/watch/" + first.gameId() + "/api/state", watchAuth, null)
                .get().statusCode()).isEqualTo(403);
        var opening = waitForBoard(first, state -> state.get("gameSeq").getAsInt() > 0
                && !state.getAsJsonArray("events").isEmpty());
        assertThat(opening.get("gameSeq").getAsInt()).isEqualTo(1);
        assertThat(opening.get("priorityPlayer").getAsString()).isEmpty();
        assertThat(opening.getAsJsonArray("players").get(0).getAsJsonObject().get("deciding").getAsBoolean())
                .isTrue();
        Path log = Path.of(first.gameDir(), "game_events.jsonl");
        byte[] before = Files.readAllBytes(log);
        assertThat(watch(first)).isEqualTo(opening);
        assertThat(Files.readAllBytes(log)).isEqualTo(before);
        var other = waitForBoard(second, state -> state.get("gameSeq").getAsInt() > 0);
        assertThat(other.get("gameSeq").getAsInt()).isEqualTo(1);
    }

    private JsonObject rpc(String endpoint, String method) throws Exception {
        var response = send("POST", endpoint, null, Map.of("jsonrpc", "2.0", "id", 1, "method", method)).get();
        assertThat(response.statusCode()).isEqualTo(200);
        return JsonParser.parseString(response.body()).getAsJsonObject().getAsJsonObject("result");
    }

    private void checkSeatAccess(LiveGame.View game) throws Exception {
        var seat = game.seats().getFirst();
        var list = send("POST", seat.endpoint(), null, Map.of("jsonrpc", "2.0", "id", 1, "method", "tools/list")).get();
        var tools = JsonParser.parseString(list.body()).getAsJsonObject().getAsJsonObject("result").getAsJsonArray("tools");
        assertThat(tools.asList()).extracting(t -> t.getAsJsonObject().get("name").getAsString())
                .containsExactlyInAnyOrder("get_game_log", "get_game_history", "get_game_state", "get_oracle_text",
                        "get_action_choices", "send_chat_message", "pass_priority", "choose_action", "concede");
        for (String forbidden : List.of("join_table", "await_game_start", "watch", "shutdown")) {
            var error = tool(seat.endpoint(), forbidden, Map.of()).get();
            assertThat(error.body()).contains("Unknown tool: " + forbidden);
        }
        String controlPort = Files.readString(work.resolve("runtime/" + seat.login() + "/port")).trim();
        assertThat(send("POST", "http://127.0.0.1:" + controlPort + "/release", null, Map.of()).get().statusCode())
                .isEqualTo(403);
    }

    private void cancelWithBlockedCall(LiveGame.View game) throws Exception {
        var bravo = game.seats().getLast();
        var pending = tool(bravo.endpoint(), "pass_priority", Map.of());
        // Use the worker's entry marker as a barrier. No delay can guarantee admission.
        Path log = work.resolve("runtime/" + bravo.login() + "/process.log");
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(15);
        while (!Files.readString(log).contains("passPriority ENTER")) {
            assertThat(System.nanoTime()).isLessThan(deadline);
            Thread.sleep(10);
        }
        assertThat(pending).isNotDone();
        URI alpha = URI.create(game.seats().getFirst().endpoint());
        try (var slow = new Socket(alpha.getHost(), alpha.getPort())) {
            slow.setSoTimeout(10_000);
            // A partial HTTP body must not hold the game open, or run after revocation.
            String header = "POST " + alpha.getPath() + " HTTP/1.1\r\nHost: " + alpha.getAuthority()
                    + "\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{";
            slow.getOutputStream().write(header.getBytes(StandardCharsets.US_ASCII));
            var cancelled = view(control("DELETE", path(game), null, 200));
            assertThat(cancelled.status()).isEqualTo("cancelled");
            assertThat(cancelled.winner()).isNull();
            assertThat(cancelled.seats()).isEmpty();
            assertCancelledLog(cancelled);
            assertThat(result(pending.get()).get("game_over").getAsBoolean()).isTrue();
            slow.getOutputStream().write('}');
            assertThat(new String(slow.getInputStream().readAllBytes(), StandardCharsets.US_ASCII))
                    .startsWith("HTTP/1.1 410");
        }
    }

    private static List<JsonObject> mcpCalls(LiveGame.View game) throws IOException {
        var lines = Files.readAllLines(Path.of(game.gameDir(), "seat-0-mcp.jsonl"));
        var calls = lines.stream().map(line -> JsonParser.parseString(line).getAsJsonObject()).toList();
        for (int i = 0; i < calls.size(); i++) {
            var row = calls.get(i);
            assertThat(row.get("game_id").getAsString()).isEqualTo(game.gameId().toString());
            assertThat(row.get("seat").getAsInt()).isZero();
            assertThat(row.get("player").getAsString()).isEqualTo("Alpha");
            assertThat(row.get("seq").getAsInt()).isEqualTo(i + 1);
            assertThat(row.get("call_id").getAsString()).isEqualTo(game.gameId() + ":0:" + (i + 1));
            assertThat(row.get("rpc_id").getAsInt()).isOne();
            assertThat(row.get("game_seq").getAsInt()).isNotNegative();
            assertThat(Instant.parse(row.get("ts").getAsString()))
                    .isAfterOrEqualTo(Instant.parse(row.get("started_at").getAsString()));
        }
        return calls;
    }

    private JsonObject sixthInteraction(LiveGame.View game) throws Exception {
        String alpha = game.seats().getFirst().endpoint();
        rpc(alpha, "initialize");
        prompt(game);
        var opening = rpc(alpha, "magebench/seatStatus");
        assertThat(opening.get("phase").getAsString()).isEqualTo("deciding");
        chooseStartingPlayer(alpha);
        var mulligan = rpc(alpha, "magebench/seatStatus");
        assertThat(mulligan.get("decision").getAsLong()).isGreaterThan(opening.get("decision").getAsLong());
        // An invalid yes/no response keeps the same mulligan decision pending.
        for (int i = 3; i <= 5; i++) {
            assertThat(result(tool(alpha, "choose_action", Map.of("choice", "9")).get())
                    .get("success").getAsBoolean()).isFalse();
            assertThat(rpc(alpha, "magebench/seatStatus")).isEqualTo(mulligan);
        }
        return result(tool(alpha, "choose_action", Map.of("choice", "9")).get());
    }

    private void chooseStartingPlayer(String alpha) throws Exception {
        var choices = result(tool(alpha, "get_action_choices", Map.of()).get()).getAsJsonArray("choices");
        String target = choices.asList().stream().map(c -> c.getAsJsonObject())
                .filter(c -> c.get("name").getAsString().equals("Alpha")).findFirst().orElseThrow()
                .get("id").getAsString();
        var choose = result(tool(alpha, "choose_action", Map.of("choice", target)).get());
        assertThat(choose.get("action_type").getAsString()).isEqualTo("GAME_ASK");
    }

    private void finishOtherTable(LiveGame.View game) throws Exception {
        String alpha = game.seats().getFirst().endpoint();
        String bravo = game.seats().getLast().endpoint();
        chooseStartingPlayer(alpha);
        checkHand(alpha, "Alpha");
        var keep = tool(alpha, "choose_action", Map.of("choice", "no"));
        assertThat(result(tool(bravo, "pass_priority", Map.of()).get()).get("action_type").getAsString())
                .isEqualTo("GAME_ASK");
        checkHand(bravo, "Bravo");
        var chat = result(tool(bravo, "send_chat_message", Map.of("message", "other table only")).get());
        assertThat(chat.get("success").getAsBoolean()).isTrue();
        var state = waitForBoard(game, board -> board.getAsJsonArray("events").toString().contains("other table only"));
        assertThat(state.getAsJsonArray("events").toString()).contains("\"from\":\"Bravo\"").doesNotContain("<font");
        var players = state.getAsJsonArray("players");
        assertThat(players.get(1).getAsJsonObject().get("deciding").getAsBoolean()).isTrue();
        for (var player : players) {
            assertThat(player.getAsJsonObject().getAsJsonArray("hand")).hasSize(7);
        }
        assertThat(result(tool(bravo, "concede", Map.of()).get()).get("success").getAsBoolean()).isTrue();
        assertThat(completed(game).winner()).isEqualTo("Alpha");
        assertThat(keep.get().statusCode()).isEqualTo(200);
        assertThat(tool(alpha, "concede", Map.of()).get().statusCode()).isEqualTo(410);
        assertThat(Files.readString(Path.of(game.gameDir(), "game_events.jsonl"))).contains("other table only");
        int finalSeq = lastEvent(game, "game_events.jsonl", "game_over").get("game_seq").getAsInt();
        var finalBoard = watch(game);
        assertThat(finalBoard.getAsJsonArray("players"))
                .noneMatch(row -> row.getAsJsonObject().get("deciding").getAsBoolean());
        assertThat(finalBoard.get("gameSeq").getAsInt()).isEqualTo(finalSeq);
        assertThat(finalBoard.get("winner").getAsString()).isEqualTo("Alpha");
        for (int i = 0; i < game.seats().size(); i++) {
            Path path = Path.of(game.gameDir(), "seat-" + i + "-final.json");
            var snapshot = JsonParser.parseString(Files.readString(path)).getAsJsonObject();
            assertThat(snapshot.getAsJsonObject("state").get("game_seq").getAsInt()).isEqualTo(finalSeq);
            assertThat(snapshot.getAsJsonObject("history").get("history").getAsString()).isNotBlank();
        }
    }

    private void checkHand(String endpoint, String name) throws Exception {
        var players = result(tool(endpoint, "get_game_state", Map.of()).get()).getAsJsonArray("players");
        assertThat(players.size()).isEqualTo(2);
        for (var entry : players) {
            var player = entry.getAsJsonObject();
            if (player.get("name").getAsString().equals(name)) {
                assertThat(player.getAsJsonArray("hand").size()).isEqualTo(7);
            } else {
                assertThat(player.has("hand")).isFalse();
            }
        }
    }

    private void prompt(LiveGame.View game) throws Exception {
        var prompt = result(tool(game.seats().getFirst().endpoint(), "pass_priority", Map.of()).get());
        assertThat(prompt.get("message").getAsString()).isEqualTo("Select a starting player");
    }

    private static void assertCancelledLog(LiveGame.View game) throws IOException {
        var end = lastEvent(game, "server_game_events.jsonl", "game_end");
        assertThat(end.get("winner").isJsonNull()).isTrue();
        assertThat(end.get("cancelled").getAsBoolean()).isTrue();
    }

    private static JsonObject lastEvent(LiveGame.View game, String file, String type) throws IOException {
        var event = JsonParser.parseString(Files.readAllLines(Path.of(game.gameDir(), file)).getLast()).getAsJsonObject();
        assertThat(event.get("type").getAsString()).isEqualTo(type);
        return event;
    }

    private static String path(LiveGame.View game) {
        return "/games/" + game.gameId();
    }

    private static LiveGame.View view(String json) {
        return JSON.fromJson(json, LiveGame.View.class);
    }

    private LiveGame.View completed(LiveGame.View game) throws Exception {
        var result = view(control("GET", path(game) + "/await?timeout=120", null, 200));
        assertThat(result.status()).as(result.toString()).isEqualTo("completed");
        assertThat(result.seats()).isEmpty();
        return result;
    }

    private CompletableFuture<HttpResponse<String>> create(String name) {
        return send("POST", url + "/games", auth, game(name, "agent"));
    }

    private static LiveGame.View running(HttpResponse<String> response) {
        assertThat(response.statusCode()).as(response.body()).isEqualTo(201);
        var game = view(response.body());
        assertThat(JsonParser.parseString(response.body()).getAsJsonObject().get("watchCommand").getAsString())
                .startsWith("uv run mage-watch ").endsWith(" " + game.gameId());
        assertThat(game.status()).as(response.body()).isEqualTo("running");
        assertThat(game.seats()).extracting(LiveGame.Seat::name).containsExactly("Alpha", "Bravo");
        return game;
    }

    private static JsonObject result(HttpResponse<String> response) {
        assertThat(response.statusCode()).as(response.body()).isEqualTo(200);
        var body = JsonParser.parseString(response.body()).getAsJsonObject();
        assertThat(body.has("error")).as(response.body()).isFalse();
        return body.getAsJsonObject("result").getAsJsonObject("structuredContent");
    }

    private CompletableFuture<HttpResponse<String>> tool(String endpoint, String name, Map<String, String> args) {
        return send("POST", endpoint, null, Map.of("jsonrpc", "2.0", "id", 1, "method", "tools/call",
                "params", Map.of("name", name, "arguments", args)));
    }

    private String control(String method, String route, Object body, int expected) throws Exception {
        var response = send(method, url + route, auth, body).get();
        assertThat(response.statusCode()).as(response.body()).isEqualTo(expected);
        return response.body();
    }

    private CompletableFuture<HttpResponse<String>> send(String method, String endpoint, String token, Object body) {
        var request = HttpRequest.newBuilder(URI.create(endpoint)).timeout(Duration.ofSeconds(180))
                .header("Content-Type", "application/json")
                .method(method, body == null ? HttpRequest.BodyPublishers.noBody()
                        : HttpRequest.BodyPublishers.ofString(JSON.toJson(body)));
        if (token != null) {
            request.header("Authorization", token);
        }
        return http.sendAsync(request.build(), HttpResponse.BodyHandlers.ofString());
    }
}
