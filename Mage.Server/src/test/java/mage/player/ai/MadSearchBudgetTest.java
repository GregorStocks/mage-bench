package mage.player.ai;

import mage.cards.decks.Deck;
import mage.constants.RangeOfInfluence;
import mage.game.GameOptions;
import mage.game.TwoPlayerMatch;
import mage.game.match.MatchOptions;
import mage.util.ThreadUtils;
import mage.util.XmageThreadFactory;
import org.junit.jupiter.api.Test;

import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class MadSearchBudgetTest {
    @Test
    void interleavedTreesOnlyChargeNodesToTheirOwnSearch() throws Exception {
        var first = new ComputerPlayer7("First", RangeOfInfluence.ALL, 1);
        var second = new ComputerPlayer7("Second", RangeOfInfluence.ALL, 1);
        var left = root(first);
        // MAD creates roots on the game thread and expands them on pooled workers.
        var factory = new XmageThreadFactory(ThreadUtils.THREAD_PREFIX_AI_SIMULATION_MAD);
        try (var worker = Executors.newSingleThreadExecutor(factory)) {
            var child = worker.submit(() -> expand(left, 2500)).get(10, TimeUnit.SECONDS);
            var right = root(second);
            worker.submit(() -> expand(right, 2600)).get(10, TimeUnit.SECONDS);

            // Together the trees exceed the 5,100-node error threshold. Neither search does.
            score(first, child);
            score(second, right);
            assertThat(left.getCount()).isEqualTo(2501);
            assertThat(right.getCount()).isEqualTo(2601);

            worker.submit(() -> expand(child, 2499)).get(10, TimeUnit.SECONDS);
            assertThat(left.getCount()).isEqualTo(5000);
            assertThat(first.exceedsNodeBudget(child)).isFalse();
            worker.submit(() -> expand(child, 1)).get(10, TimeUnit.SECONDS);
            assertThat(first.exceedsNodeBudget(left)).isTrue();
            assertThat(second.exceedsNodeBudget(right)).isFalse();

            worker.submit(() -> expand(child, 100)).get(10, TimeUnit.SECONDS);
            assertThat(left.getCount()).isEqualTo(5101);
            assertThatThrownBy(() -> score(first, child)).isInstanceOf(IllegalStateException.class)
                    .hasMessageContaining("5101 nodes");
            score(second, right);
            assertThat(right.getCount()).isEqualTo(2601);
        }
    }

    private static SimulationNode2 root(ComputerPlayer7 player) throws Exception {
        var options = new MatchOptions("Test", "Two Player Duel", false);
        options.setWinsNeeded(1);
        options.setSkipInitShuffling(true);
        var match = new TwoPlayerMatch(options);
        match.addPlayer(player, new Deck());
        match.addPlayer(new ComputerPlayer("Opponent", RangeOfInfluence.ALL), new Deck());
        match.startGame();
        var game = match.getGame();
        game.setGameOptions(new GameOptions());
        game.getPlayers().values().forEach(p -> p.beginTurn(game));
        return new SimulationNode2(null, player.createSimulation(game), player.maxDepth, player.getId());
    }

    private static SimulationNode2 expand(SimulationNode2 parent, int count) {
        // Count discarded candidates too, just as a real search does when it prunes siblings.
        var last = parent;
        for (int i = 0; i < count; i++) {
            last = new SimulationNode2(parent, parent.getGame(), parent.getDepth() - 1, parent.getPlayerId());
        }
        return last;
    }

    private static void score(ComputerPlayer7 player, SimulationNode2 node) {
        player.addActions(node, 0, Integer.MIN_VALUE, Integer.MAX_VALUE);
    }
}
