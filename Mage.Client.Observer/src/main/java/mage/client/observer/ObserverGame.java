package mage.client.observer;

import mage.cards.Card;
import mage.client.util.IgnoreList;
import mage.interfaces.WatchResult;
import mage.interfaces.callback.ClientCallback;
import mage.interfaces.callback.ClientCallbackMethod;
import mage.remote.Session;
import mage.view.ChatMessage;
import mage.view.GameClientMessage;
import mage.view.GameView;
import mage.view.TableClientMessage;

import java.nio.file.Path;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;

/** All mutable observation state belongs to exactly one table, including its log writer. */
final class ObserverGame {
    final Path directory;
    final UUID tableId;
    final boolean watchOnStart;
    final CompletableFuture<Void> watching = new CompletableFuture<>();
    final CompletableFuture<Void> ended = new CompletableFuture<>();
    boolean started;
    volatile UUID gameId;

    private final ObserverGameEventLogger events = new ObserverGameEventLogger();
    private final RoundTracker rounds = new RoundTracker();
    private final Map<String, Card> loadedCards = new HashMap<>();
    private final ObserverHands hands = new ObserverHands();
    // Only the ordered callback thread publishes. Readers never enter the lifecycle lock.
    private volatile ObserverSnapshot latest;
    private UUID chatId;

    ObserverGame(Path directory, UUID tableId, boolean watchOnStart) {
        this.directory = directory;
        this.tableId = tableId;
        this.watchOnStart = watchOnStart;
    }

    boolean acceptsWatch(UUID table, UUID id) {
        return tableId.equals(table) && chatId == null && (watchOnStart || id.equals(gameId));
    }

    synchronized void handle(Session session, ClientCallback callback) {
        if (ended.isDone()) {
            return;
        }
        UUID id = callback.getObjectId();
        ClientCallbackMethod method = callback.getMethod();
        if (method == ClientCallbackMethod.WATCHGAME) {
            callback.decompressData();
            TableClientMessage message = (TableClientMessage) callback.getData();
            if (acceptsWatch(message.getCurrentTableId(), id)) {
                attach(session, id);
            }
            return;
        }
        if (chatId == null) {
            return;
        }
        if (method == ClientCallbackMethod.CHATMESSAGE && chatId.equals(id)) {
            callback.decompressData();
            ChatMessage chat = (ChatMessage) callback.getData();
            if (chat.getUsername() != null && IgnoreList.IGNORED_MESSAGE_TYPES.contains(chat.getMessageType())
                    && IgnoreList.userIsIgnored(session.getServerHost(), chat.getUsername())) {
                return;
            }
            var event = events.logChat(chat.getMessageType(), chat.getMessage(), chat.getUsername());
            if (event != null) {
                latest = latest.withEvent(event);
            }
            return;
        }
        if (!gameId.equals(id)) {
            return;
        }
        callback.decompressData();
        switch (method) {
            case GAME_INIT, GAME_UPDATE -> recordView(session, (GameView) callback.getData());
            case GAME_UPDATE_AND_INFORM -> recordView(session, ((GameClientMessage) callback.getData()).getGameView());
            case GAME_OVER -> {
                GameClientMessage message = (GameClientMessage) callback.getData();
                recordView(session, message.getGameView());
                events.logGameOver(message.getMessage());
                ended.complete(null);
            }
            case GAME_ERROR -> fail(new IllegalStateException("Game failed: " + callback.getData()));
        }
    }

    private void attach(Session session, UUID id) {
        gameId = id;
        chatId = session.getGameChatId(id).orElseThrow(() -> new IllegalStateException("Missing chat for " + id));
        if (!session.joinChat(chatId)) {
            throw new IllegalStateException("Could not join chat " + chatId);
        }
        WatchResult result = session.watchGame(id);
        if (!result.isSuccess()) {
            throw new IllegalStateException("Failed to watch " + id + ": " + result.getFailReason());
        }
    }

    private void recordView(Session session, GameView view) {
        Objects.requireNonNull(view, "Missing observer game view");
        // As on the desktop, begin the log with the first view, after joining game chat.
        events.init(directory);
        hands.requestPermissions(session, gameId, view);
        rounds.update(view);
        events.writeStateSnapshotIfChanged(view, rounds, loadedCards);
        latest = new ObserverSnapshot(view, latest == null ? List.of() : latest.events());
        // For bots, GAME_INIT is captured before the worker even opens its log.
        // Acknowledge /start-match on the first view of actual play. Bridge
        // seats already have a game and must be able to answer the first prompt.
        if (!watchOnStart || view.getGameSeq() > 0) {
            watching.complete(null);
        }
    }

    ObserverSnapshot snapshot() {
        return latest;
    }

    void fail(Throwable failure) {
        watching.completeExceptionally(failure);
        ended.completeExceptionally(failure);
    }

    synchronized void close(Session session) {
        events.close();
        if (chatId != null && !session.leaveChat(chatId)) {
            throw new IllegalStateException("Could not leave chat " + chatId);
        }
    }

    void cancel() {
        fail(new IllegalStateException("Table " + tableId + " cancelled"));
    }
}
