package mage.server.game;

import mage.cards.CardSetInfo;
import mage.cards.basiclands.Island;
import mage.cards.decks.Deck;
import mage.constants.RangeOfInfluence;
import mage.constants.Rarity;
import mage.game.Game;
import mage.game.GameOptions;
import mage.game.TwoPlayerMatch;
import mage.game.match.MatchOptions;
import mage.player.human.HumanPlayer;
import mage.util.RandomUtil;
import mage.util.ThreadUtils;
import mage.util.XmageThreadFactory;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.util.ArrayList;
import java.util.List;
import java.util.Random;
import java.util.concurrent.Callable;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.function.BiConsumer;

import static org.assertj.core.api.Assertions.assertThat;

class GameRandomTest {
    private record Sample(boolean coin, int die, double fraction, int integer, List<Integer> shuffle) {}

    private static Sample sample(Game game, HumanPlayer player) {
        var library = player.getLibrary();
        var before = library.getCardList();
        library.shuffle();
        var order = library.getCardList().stream().map(before::indexOf).toList();
        return new Sample(player.flipCoinResult(game), player.rollDieResult(20, game),
                RandomUtil.nextDouble(), RandomUtil.nextInt(), order);
    }

    private static GameWorker duel(boolean deterministic, BiConsumer<Game, HumanPlayer> onPrompt) throws Exception {
        MatchOptions options = new MatchOptions("Test", "Two Player Duel", false);
        options.setWinsNeeded(1);
        options.setSkipInitShuffling(deterministic);
        TwoPlayerMatch match = new TwoPlayerMatch(options);
        var alice = new HumanPlayer("Alice", RangeOfInfluence.ALL, 0);
        var cards = new Deck();
        for (int i = 0; i < 8; i++) {
            cards.getCards().add(new Island(alice.getId(), new CardSetInfo("Island", "10E", "368", Rarity.LAND)));
        }
        match.addPlayer(alice, cards);
        match.addPlayer(new HumanPlayer("Bob", RangeOfInfluence.ALL, 0), new Deck());
        match.startGame();
        if (deterministic) {
            assertThat(match.getPlayers()).extracting(p -> p.getName()).containsExactly("Alice", "Bob");
        }
        Game game = match.getGame();
        GameOptions gameOptions = new GameOptions();
        gameOptions.skipInitShuffling = deterministic;
        game.setGameOptions(gameOptions);
        game.addPlayerQueryEventListener(event -> {
            onPrompt.accept(game, alice);
            game.requestCancellation();
        });
        return new GameWorker(game, alice.getId(), new GameCallback() {
            @Override
            public void endGameWithResult(String result) {
                // Each test ends the game at its first prompt.
            }

            @Override
            public void endGameWithError(Throwable error) {
                throw new AssertionError(error);
            }
        });
    }

    @Test
    void startingAndPlayingAnotherSeededTableDoesNotChangeTheFirstSequence() throws Exception {
        var solo = new ArrayList<Sample>();
        var first = new ArrayList<Sample>();
        var second = new ArrayList<Sample>();
        var paused = new CompletableFuture<Void>();
        var resume = new CompletableFuture<Void>();
        try (var pool = Executors.newFixedThreadPool(2)) {
            pool.submit(duel(true, (game, player) -> {
                solo.add(sample(game, player));
                solo.add(sample(game, player));
            })).get(10, TimeUnit.SECONDS);
            var playing = pool.submit(duel(true, (game, player) -> {
                first.add(sample(game, player));
                paused.complete(null);
                resume.join();
                first.add(sample(game, player));
            }));
            try {
                paused.get(10, TimeUnit.SECONDS);
                pool.submit(duel(true, (game, player) -> {
                    second.add(sample(game, player));
                    second.add(sample(game, player));
                })).get(10, TimeUnit.SECONDS);
            } finally {
                resume.complete(null);
            }
            playing.get(10, TimeUnit.SECONDS);
        }
        assertThat(solo).hasSize(2);
        assertThat(solo.getFirst().shuffle()).hasSize(8);
        assertThat(second).isEqualTo(solo);
        assertThat(first).isEqualTo(solo);
    }

    @ParameterizedTest
    @ValueSource(strings = {ThreadUtils.THREAD_PREFIX_AI_SIMULATION_MAD, ThreadUtils.THREAD_PREFIX_AI_SIMULATION_MCTS})
    void simulationSeedsFollowSubmissionOrderWithoutConsumingGameDraws(String worker) throws Exception {
        var first = simulations();
        var second = simulations();
        try (var pool = Executors.newSingleThreadExecutor(new XmageThreadFactory(worker))) {
            Random outside = pool.submit(RandomUtil::getRandom).get(10, TimeUnit.SECONDS);
            int left = pool.submit(first.getFirst()).get(10, TimeUnit.SECONDS);
            int right = pool.submit(first.getLast()).get(10, TimeUnit.SECONDS);
            assertThat(left).isNotEqualTo(right);
            assertThat(pool.submit(second.getLast()).get(10, TimeUnit.SECONDS)).isEqualTo(right);
            assertThat(pool.submit(second.getFirst()).get(10, TimeUnit.SECONDS)).isEqualTo(left);
            assertThat(pool.submit(RandomUtil::getRandom).get(10, TimeUnit.SECONDS)).isSameAs(outside);
        }
    }

    private static List<Callable<Integer>> simulations() {
        return RandomUtil.runWithFreshRandom(() -> {
            RandomUtil.setSeed(42);
            // MCTS prepares hidden cards on the game thread, then submits parallel searches.
            RandomUtil.runSimulation(RandomUtil::nextInt);
            var left = RandomUtil.forSimulation(GameRandomTest::simulatedDraw);
            var right = RandomUtil.forSimulation(GameRandomTest::simulatedDraw);
            assertThat(RandomUtil.nextInt()).isEqualTo(new Random(42).nextInt());
            return List.of(left, right);
        });
    }

    private static int simulatedDraw() {
        ThreadUtils.ensureRunInGameThread();
        return RandomUtil.nextInt();
    }

    @Test
    void aReusedWorkerDoesNotCarryASeedIntoAnUnseededGame() throws Exception {
        List<Random> streams = new ArrayList<>();
        try (var pool = Executors.newSingleThreadExecutor()) {
            Random outside = pool.submit(RandomUtil::getRandom).get(10, TimeUnit.SECONDS);
            for (boolean seeded : List.of(true, false)) {
                pool.submit(duel(seeded, (game, player) -> streams.add(RandomUtil.getRandom())))
                        .get(10, TimeUnit.SECONDS);
                assertThat(pool.submit(RandomUtil::getRandom).get(10, TimeUnit.SECONDS)).isSameAs(outside);
            }
            assertThat(streams).hasSize(2).doesNotContain(outside);
            assertThat(streams.getFirst()).isNotSameAs(streams.getLast());
        }
    }
}
