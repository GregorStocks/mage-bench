package mage.server.game;

import mage.cards.decks.Deck;
import mage.constants.RangeOfInfluence;
import mage.game.Game;
import mage.game.Table;
import mage.game.match.MatchOptions;
import mage.interfaces.callback.ClientCallbackMethod;
import mage.players.Player;
import mage.players.PlayerType;
import mage.server.MageServerImpl;
import mage.server.TableController;
import mage.server.TestManagerFactory;
import mage.server.User;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.util.Set;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class ObserverTableTest {
    @BeforeAll
    static void loadPlugins() {
        TestManagerFactory.ensurePluginsLoaded();
    }

    private static MatchOptions cpuDuel() {
        MatchOptions options = new MatchOptions("CPU duel", "Two Player Duel", false);
        options.getPlayerTypes().add(PlayerType.COMPUTER_MAD);
        options.getPlayerTypes().add(PlayerType.COMPUTER_MAD);
        options.setWinsNeeded(1);
        options.setDeckType("Constructed - Freeform Unlimited");
        options.setSpectatorsAllowed(true);
        options.setBannedUsers(Set.of("Banned"));
        options.setWatchBeforeStart(true);
        return options;
    }

    @Test
    void rejectsAnOwnerWaitThatCouldBlockAPlayer() {
        TestManagerFactory managers = new TestManagerFactory();
        User host = managers.addUser("Host");
        MatchOptions options = cpuDuel();
        options.getPlayerTypes().set(1, PlayerType.HUMAN);
        assertThatThrownBy(() -> managers.tableManager().createTable(UUID.randomUUID(), host.getId(), options))
                .isInstanceOf(IllegalArgumentException.class).hasMessageContaining("all-computer");
    }

    private static Table startCpuDuel(TestManagerFactory managers, UUID roomId, User host) throws Exception {
        Table table = managers.tableManager().createTable(roomId, host.getId(), cpuDuel());
        TableController owner = managers.tableManager().getController(table.getId()).orElseThrow();
        for (String name : new String[]{"Alpha", "Bravo"}) {
            Player bot = PlayerFactory.instance.createPlayer(PlayerType.COMPUTER_MAD, name, RangeOfInfluence.ALL, 1).orElseThrow();
            owner.addPlayer(host.getId(), bot, PlayerType.COMPUTER_MAD, new Deck());
        }
        assertThat(owner.changeTableStateToStarting()).isTrue();
        owner.startMatch(host.getId());
        return table;
    }

    @Test
    void missingOwnerReleasesTableAtJoinDeadline() throws Exception {
        TestManagerFactory managers = new TestManagerFactory();
        User host = managers.addConnectedUser("Host");
        User other = managers.addUser("Other");
        Table table = startCpuDuel(managers, managers.gamesRoomManager().getMainRoomId(), host);
        Game game = table.getMatch().getGame();
        GameController controller = managers.gameManager().getGameController().get(game.getId());
        try {
            assertThat(controller.watch(other.getId()).isSuccess()).isTrue();
            controller.expireOwnerWait();
            assertThat(game.hasEnded()).isTrue();
            assertThat(other.getGameInfo()).doesNotContain("Watch:");
            assertThat(controller.watch(host.getId()).isSuccess()).isFalse();
            assertThat(managers.gameManager().getGameController()).doesNotContainKey(game.getId());
            assertThat(managers.tableManager().getController(table.getId())).isEmpty();
        } finally {
            managers.tableManager().removeTable(table.getId());
        }
    }

    @Test
    void watchingAndCancellingALiveCpuGame() throws Exception {
        TestManagerFactory managers = new TestManagerFactory();
        MageServerImpl server = new MageServerImpl(managers, "", true, false);
        var host = managers.addConnectedUser("Host");
        User other = managers.addUser("Other");
        User banned = managers.addUser("Banned");
        UUID roomId = managers.gamesRoomManager().getMainRoomId();
        Table table = startCpuDuel(managers, roomId, host);
        Game game = table.getMatch().getGame();
        GameController controller = managers.gameManager().getGameController().get(game.getId());
        try {
            assertThat(host.getCallbacks()).anyMatch(call -> call.getMethod() == ClientCallbackMethod.WATCHGAME
                    && call.getObjectId().equals(game.getId()));
            assertThat(controller.watch(banned.getId()).isSuccess()).isFalse();
            assertThat(controller.watch(other.getId()).isSuccess()).isTrue();
            assertThat(game.getPlayers().values()).allSatisfy(bot -> assertThat(bot.getUsersAllowedToSeeHandCards()).isEmpty());
            assertThat(controller.watch(host.getId()).isSuccess()).isTrue();
            assertThat(game.getPlayers().values()).allSatisfy(bot ->
                    assertThat(bot.getUsersAllowedToSeeHandCards()).containsExactly(host.getId()));
            assertThat(controller.watch(host.getId()).isSuccess()).isFalse();
            controller.expireOwnerWait();
            assertThat(game.hasEnded()).isFalse();
        } finally {
            server.tableRemove(host.getSessionId(), roomId, table.getId());
        }
        assertThat(game.hasEnded()).isTrue();
        assertThat(host.getGameInfo()).doesNotContain("Watch:");
        assertThat(other.getGameInfo()).doesNotContain("Watch:");
        assertThat(host.getCallbacks()).anyMatch(call -> call.getMethod() == ClientCallbackMethod.GAME_OVER
                && call.getObjectId().equals(game.getId()));
        assertThat(managers.gameManager().getGameController()).doesNotContainKey(game.getId());
        assertThat(managers.tableManager().getController(table.getId())).isEmpty();
    }

    @Test
    void chatMembershipAndCancellationTakeEffectBeforeReply() throws Exception {
        // TestManagerFactory discards queued calls. These RPCs must finish on the calling thread.
        TestManagerFactory managers = new TestManagerFactory();
        MageServerImpl server = new MageServerImpl(managers, "", true, false);
        User host = managers.addConnectedUser("Host");
        UUID roomId = managers.gamesRoomManager().getMainRoomId();
        Table table = managers.tableManager().createTable(roomId, host.getId(), cpuDuel());
        UUID chat = managers.tableManager().getController(table.getId()).orElseThrow().getChatId();
        server.chatJoin(chat, host.getSessionId(), host.getName());
        assertThat(managers.chatManager().getChatSessions()).anyMatch(session ->
                session.getChatId().equals(chat) && session.hasUser(host.getId(), false));
        server.tableRemove(host.getSessionId(), roomId, table.getId());
        assertThat(managers.tableManager().getController(table.getId())).isEmpty();
        assertThat(managers.chatManager().getChatSessions()).noneMatch(session -> session.getChatId().equals(chat));
    }
}
