package mage.server.game;

import mage.cards.decks.Deck;
import mage.collectors.services.ServerGameEventLogCollector;
import mage.constants.RangeOfInfluence;
import mage.game.Game;
import mage.game.GameOptions;
import mage.game.TwoPlayerMatch;
import mage.game.match.MatchOptions;
import mage.player.human.HumanPlayer;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

class FailedGameTest {

    @Test
    void engineFailureDoesNotAwardTheSoleSurvivorAWin(@TempDir Path logDir) throws Exception {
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
        game.endWithError("critical test failure");
        collector.onGameEnd(game);
        match.endGame();

        assertThat(game.hasEnded()).isTrue();
        assertThat(game.isADraw()).isFalse();
        assertThat(game.getWinner()).contains("failed");
        assertThat(alice.hasWon()).isFalse();
        assertThat(alice.hasLost()).isFalse();
        assertThat(match.hasEnded()).isTrue();
        assertThat(match.getDraws()).isZero();
        assertThat(match.getPlayers()).allSatisfy(player -> assertThat(player.getWins()).isZero());
        List<String> events = Files.readAllLines(logDir.resolve("server_game_events.jsonl"));
        assertThat(events.getLast()).contains("\"type\":\"game_end\"", "\"winner\":null", "\"error\":\"critical test failure\"");
    }
}
