package mage.server.game;

import mage.cards.decks.Deck;
import mage.constants.RangeOfInfluence;
import mage.game.GameOptions;
import mage.game.TwoPlayerMatch;
import mage.game.match.MatchOptions;
import mage.interfaces.callback.ClientCallbackMethod;
import mage.player.human.HumanPlayer;
import mage.server.TestManagerFactory;
import mage.util.MessageToClient;
import org.junit.jupiter.api.Test;

import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;

class GameControllerOpeningTest {
    @Test
    void idleTimerStartsWithTheOpeningPrompt() throws Exception {
        try (var calls = Executors.newSingleThreadExecutor();
             var timers = new ScheduledThreadPoolExecutor(1)) {
            timers.setRemoveOnCancelPolicy(true);
            timers.setExecuteExistingDelayedTasksAfterShutdownPolicy(false);
            var managers = new TestManagerFactory(false, new TestManagerFactory.NoOpThreadExecutor() {
                @Override public ExecutorService getCallExecutor() { return calls; }
                @Override public ScheduledExecutorService getTimeoutIdleExecutor() { return timers; }
            });
            var alice = managers.addConnectedUser("Alice");
            var bob = managers.addConnectedUser("Bob");
            var first = new HumanPlayer("Alice", RangeOfInfluence.ALL, 0);
            var second = new HumanPlayer("Bob", RangeOfInfluence.ALL, 0);
            var match = new TwoPlayerMatch(new MatchOptions("Duel", "Two Player Duel", false));
            match.addPlayer(first, new Deck());
            match.addPlayer(second, new Deck());
            match.startGame();
            var game = match.getGame();
            game.setGameOptions(new GameOptions());
            var players = Map.of(alice.getId(), first.getId(), bob.getId(), second.getId());
            var controller = new GameController(managers, game, new ConcurrentHashMap<>(players),
                    UUID.randomUUID(), first.getId());
            try {
                // Hold the game worker. Knowing who will choose is not a prompt.
                game.getState().setChoosingPlayerId(first.getId());
                controller.join(alice.getId());
                controller.join(bob.getId());
                calls.submit(() -> {}).get(10, TimeUnit.SECONDS);
                assertThat(alice.getCallbacks()).anyMatch(call -> call.getMethod() == ClientCallbackMethod.GAME_INIT);
                assertThat(timers.getQueue()).isEmpty();

                game.fireSelectTargetEvent(first.getId(), new MessageToClient("Who starts?"),
                        Set.of(first.getId(), second.getId()), true, null);
                assertThat(alice.getCallbacks()).anyMatch(call -> call.getMethod() == ClientCallbackMethod.GAME_TARGET);
                assertThat(timers.getQueue()).hasSize(1);
            } finally {
                controller.cleanUp();
            }
            assertThat(timers.getQueue()).isEmpty();
        }
    }
}
