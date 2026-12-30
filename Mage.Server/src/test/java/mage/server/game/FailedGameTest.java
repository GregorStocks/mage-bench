package mage.server.game;

import mage.cards.decks.Deck;
import mage.collectors.services.ServerGameEventLogCollector;
import mage.constants.RangeOfInfluence;
import mage.game.Game;
import mage.game.GameOptions;
import mage.game.TwoPlayerMatch;
import mage.game.match.MatchOptions;
import mage.player.human.HumanPlayer;
import mage.util.ThreadUtils;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

import static org.assertj.core.api.Assertions.assertThat;

class FailedGameTest {

    @Test
    void cancellationDuringStartingPlayerCallbackDoesNotMissTheWakeup() throws Exception {
        MatchOptions options = new MatchOptions("Benchmark", "Two Player Duel", false);
        options.setWinsNeeded(1);
        TwoPlayerMatch match = new TwoPlayerMatch(options);
        HumanPlayer alice = new HumanPlayer("Alice", RangeOfInfluence.ALL, 0);
        HumanPlayer bob = new HumanPlayer("Bob", RangeOfInfluence.ALL, 0);
        match.addPlayer(alice, new Deck());
        match.addPlayer(bob, new Deck());
        match.startGame();
        Game game = match.getGame();
        game.setGameOptions(new GameOptions());
        AtomicBoolean prompted = new AtomicBoolean();
        game.addPlayerQueryEventListener(event -> {
            // The prompt is open but HumanPlayer has not started waiting yet.
            prompted.set(true);
            game.requestCancellation();
        });

        try (var executor = Executors.newSingleThreadExecutor(Thread.ofPlatform()
                .name(ThreadUtils.THREAD_PREFIX_GAME + " cancellation").factory())) {
            var worker = executor.submit(() -> game.start(alice.getId()));
            try {
                worker.get(5, TimeUnit.SECONDS);
            } finally {
                worker.cancel(true);
            }
        }
        assertThat(prompted).isTrue();
        assertThat(game.hasEnded()).isTrue();
        assertThat(game.wasCancelled()).isTrue();
        assertThat(game.isADraw()).isFalse();
        assertThat(alice.hasWon() || bob.hasWon()).isFalse();
    }

    @ParameterizedTest
    @ValueSource(booleans = {true, false})
    void interruptedGameDoesNotAwardTheSoleSurvivorAWin(boolean cancelled, @TempDir Path logDir) throws Exception {
        MatchOptions options = new MatchOptions("Benchmark", "Two Player Duel", false);
        options.setWinsNeeded(1);
        TwoPlayerMatch match = new TwoPlayerMatch(options);
        HumanPlayer alice = new HumanPlayer("Alice", RangeOfInfluence.ALL, 0);
        HumanPlayer bob = new HumanPlayer("Bob", RangeOfInfluence.ALL, 0);
        match.addPlayer(alice, new Deck());
        match.addPlayer(bob, new Deck());
        match.startGame();
        Game game = match.getGame();
        GameOptions gameOptions = new GameOptions();
        gameOptions.gameLogDir = logDir.toString();
        game.setGameOptions(gameOptions);
        ServerGameEventLogCollector collector = new ServerGameEventLogCollector();
        collector.onGameStart(game);

        bob.leave();
        if (cancelled) {
            game.requestCancellation();
            game.checkIfGameIsOver();
        } else {
            game.endWithError("critical test failure");
            game.requestCancellation(); // A late request cannot change the recorded outcome.
        }
        collector.onGameEnd(game);
        match.endGame();

        assertThat(game.hasEnded()).isTrue();
        assertThat(game.isADraw()).isFalse();
        assertThat(game.wasCancelled()).isEqualTo(cancelled);
        assertThat(game.getWinner()).contains(cancelled ? "cancelled" : "failed");
        assertThat(alice.hasWon()).isFalse();
        assertThat(alice.hasLost()).isFalse();
        assertThat(match.hasEnded()).isTrue();
        assertThat(match.getDraws()).isZero();
        assertThat(match.getPlayers()).allSatisfy(player -> assertThat(player.getWins()).isZero());
        List<String> events = Files.readAllLines(logDir.resolve("server_game_events.jsonl"));
        assertThat(events.getLast()).contains("\"type\":\"game_end\"", "\"winner\":null",
                cancelled ? "\"cancelled\":true" : "\"error\":\"critical test failure\"");
    }
}
