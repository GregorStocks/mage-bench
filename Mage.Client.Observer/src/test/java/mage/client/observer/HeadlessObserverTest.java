package mage.client.observer;

import mage.interfaces.WatchResult;
import mage.interfaces.callback.ClientCallback;
import mage.interfaces.callback.ClientCallbackMethod;
import mage.remote.SessionImpl;
import mage.view.TableClientMessage;
import org.junit.Rule;
import org.junit.Test;
import org.junit.rules.TemporaryFolder;

import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;

import static mage.interfaces.callback.ClientCallbackMethod.*;
import static org.junit.Assert.*;

public class HeadlessObserverTest {
    @Rule
    public TemporaryFolder folder = new TemporaryFolder();

    @Test
    public void pingsUntilTheLifetimePipeCloses() throws Exception {
        var stopped = new CompletableFuture<Void>();
        var session = new SessionImpl(null) {
            int pings;

            @Override public void ping() {
                if (++pings == 2) {
                    stopped.complete(null);
                }
            }
        };
        HeadlessObserver.awaitShutdown(session, stopped, 0);
        assertEquals(2, session.pings);
    }

    @Test
    public void disconnectDuringPingFailsTheObserver() {
        var stopped = new CompletableFuture<Void>();
        var failure = new IllegalStateException("Observer disconnected from XMage");
        var session = new SessionImpl(null) {
            @Override public void ping() {
                assertTrue(stopped.completeExceptionally(failure));
            }
        };
        var thrown = assertThrows(ExecutionException.class,
                () -> HeadlessObserver.awaitShutdown(session, stopped, 0));
        assertSame(failure, thrown.getCause());
    }

    @Test
    public void terminalCallbackCannotOvertakeAnEarlierBatchOrStartTheNextTable() {
        List<ClientCallbackMethod> delivered = new ArrayList<>();
        var queue = new HeadlessObserver.OrderedCallbacks(callback -> delivered.add(callback.getMethod()));
        UUID id = UUID.randomUUID();
        ClientCallback init = new ClientCallback(GAME_INIT, id);
        ClientCallback chat = new ClientCallback(CHATMESSAGE, UUID.randomUUID());
        ClientCallback end = new ClientCallback(GAME_OVER, id);
        ClientCallback next = new ClientCallback(WATCHGAME, UUID.randomUUID());
        init.setMessageId(1);
        chat.setMessageId(2);
        end.setMessageId(3);
        next.setMessageId(4);
        queue.accept(end);
        queue.accept(init);
        queue.accept(next);
        assertEquals(List.of(GAME_INIT), delivered);
        queue.accept(chat);
        assertEquals(List.of(GAME_INIT, CHATMESSAGE, GAME_OVER, WATCHGAME), delivered);
    }

    @Test
    public void cancellationRemovesTheTableEvenIfLeavingChatFails() throws Exception {
        UUID table = UUID.randomUUID();
        UUID id = UUID.randomUUID();
        UUID chat = UUID.randomUUID();
        UUID room = UUID.randomUUID();
        List<UUID> calls = new ArrayList<>();
        SessionImpl session = new SessionImpl(null) {
            @Override public UUID getMainRoomId() { return room; }
            @Override public Optional<UUID> getGameChatId(UUID gameId) { return Optional.of(chat); }
            @Override public boolean joinChat(UUID chatId) { return calls.add(chatId); }
            @Override public WatchResult watchGame(UUID gameId) {
                calls.add(gameId);
                return WatchResult.ok();
            }
            @Override public boolean leaveChat(UUID chatId) {
                calls.add(chatId);
                return false;
            }
            @Override public boolean removeTable(UUID roomId, UUID tableId) {
                assertEquals(room, roomId);
                return calls.add(tableId);
            }
        };
        ObserverGame game = new ObserverGame(folder.getRoot().toPath(), table, true);
        game.handle(session, new ClientCallback(WATCHGAME, UUID.randomUUID(),
                new TableClientMessage().withTable(UUID.randomUUID(), null)));
        assertTrue(calls.isEmpty());
        game.handle(session, new ClientCallback(WATCHGAME, id, new TableClientMessage().withTable(table, null)));
        game.handle(session, new ClientCallback(GAME_ERROR, UUID.randomUUID(), "previous game"));
        assertFalse(game.ended.isDone());
        game.cancel();
        assertThrows(IllegalStateException.class, () -> new ObserverTables(session).finishTable(game));
        game.handle(session, new ClientCallback(WATCHGAME, id, new TableClientMessage().withTable(table, null)));
        assertEquals(List.of(chat, id, chat, table), calls);
        assertTrue(game.watching.isCompletedExceptionally());
        assertTrue(game.ended.isCompletedExceptionally());
    }
}
