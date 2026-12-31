package mage.player.ai;

import mage.cards.decks.Deck;
import mage.constants.RangeOfInfluence;
import mage.game.GameOptions;
import mage.game.TwoPlayerMatch;
import mage.game.match.MatchOptions;
import mage.game.turn.CombatPhase;
import mage.game.turn.DeclareAttackersStep;
import mage.player.human.HumanPlayer;
import mage.util.ThreadUtils;
import org.junit.jupiter.api.Test;

import java.time.Duration;
import java.util.List;
import java.util.concurrent.Callable;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class MonteCarloWorkerTest {
    @Test
    void aTerminalChildIsScoredWithoutResumingTheFinishedDuel() throws Exception {
        var options = new MatchOptions("Test", "Two Player Duel", false);
        options.setWinsNeeded(1);
        var match = new TwoPlayerMatch(options);
        var attacker = new HumanPlayer("Alpha", RangeOfInfluence.ALL, 0);
        var defender = new HumanPlayer("Bravo", RangeOfInfluence.ALL, 0);
        match.addPlayer(attacker, new Deck());
        match.addPlayer(defender, new Deck());
        match.startGame();
        var game = match.getGame();
        game.setGameOptions(new GameOptions());
        game.getPlayers().values().forEach(p -> p.beginTurn(game));
        game.getState().setActivePlayerId(attacker.getId());
        game.getTurn().setPhase(new CombatPhase());
        game.getTurn().getPhase().setStep(new DeclareAttackersStep());
        game.getPlayer(defender.getId()).leave();
        var node = new MCTSNode(attacker.getId(), game);
        assertThat(node.isTerminal()).isTrue();
        assertThat(node.simulate(attacker.getId())).isEqualTo(1);
        assertThat(node.simulate(defender.getId())).isEqualTo(-1);
    }

    @Test
    void interruptedSearchJoinsWorkersBeforeReleasingTheTree() throws Exception {
        var owner = new CompletableFuture<Thread>();
        var worker = new CompletableFuture<Thread>();
        var stopped = new CompletableFuture<Void>();
        var release = new CountDownLatch(1);
        Callable<Boolean> search = () -> {
            worker.complete(Thread.currentThread());
            try {
                release.await();
                return true;
            } finally {
                stopped.complete(null);
            }
        };
        try (var pool = Executors.newSingleThreadExecutor()) {
            var game = pool.submit(() -> {
                owner.complete(Thread.currentThread());
                ComputerPlayerMCTS.runSimulations(List.of(search), 60);
            });
            try {
                var thread = worker.get(10, TimeUnit.SECONDS);
                owner.get(10, TimeUnit.SECONDS).interrupt();
                assertThatThrownBy(() -> game.get(10, TimeUnit.SECONDS)).hasRootCauseInstanceOf(InterruptedException.class);
                assertThat(stopped).isCompleted();
                assertThat(thread.join(Duration.ofSeconds(5))).isTrue();
            } finally {
                release.countDown();
            }
        }
    }

    @Test
    void simulationErrorsReachTheGame() {
        var failure = new IllegalArgumentException("invalid search state");
        Callable<Boolean> search = () -> {
            ThreadUtils.ensureRunInGameThread();
            throw failure;
        };
        assertThatThrownBy(() -> ComputerPlayerMCTS.runSimulations(List.of(search), 10))
                .isInstanceOf(IllegalStateException.class).hasCause(failure);
    }
}
