package mage.server.game;

import mage.game.BridgeLogEntry;
import mage.game.Game;
import mage.game.Table;
import mage.interfaces.callback.ClientCallback;
import mage.interfaces.callback.ClientCallbackMethod;
import mage.players.Player;
import mage.server.User;
import mage.server.managers.UserManager;
import mage.util.ThreadUtils;
import mage.view.GameClientMessage;
import mage.view.GameEndView;
import mage.view.GameView;
import mage.view.SimpleCardsView;
import org.apache.log4j.Logger;

import java.util.List;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Function;

/**
 * @author BetaSteward_at_googlemail.com
 */
public class GameSessionWatcher {

    protected static final Logger logger = Logger.getLogger(GameSessionWatcher.class);

    /**
     * A pristine game copy published by GameController, plus the game seq captured at
     * publish time. Render views from separate copies because GameView construction
     * mutates its source (e.g. StackAbility.newId).
     */
    public record GameSnapshot(Game game, int gameSeq) {

        public static GameSnapshot capture(Game quiescentGame) {
            Game snapshot = copyForView(quiescentGame);
            return new GameSnapshot(snapshot, snapshot.getGameSeq());
        }
    }

    // Game.copy() clears undo bookmarks because simulations have no parent rollback history.
    // Only view copies need the saved count, which PlayerView exposes to the controller alone.
    protected static Game copyForView(Game source) {
        Game copy = source.copy();
        for (Player player : source.getPlayers().values()) {
            copy.getPlayer(player.getId()).setStoredBookmark(player.getStoredBookmark());
        }
        return copy;
    }

    private final UserManager userManager;
    protected final UUID userId;
    protected final Game game;
    // Last snapshot published by GameController (shared by all sessions of the game,
    // read-only here). Never null: seeded before the game starts.
    private final AtomicReference<GameSnapshot> lastStableGame;
    protected boolean killed = false;
    protected final boolean isPlayer;
    private int bridgeEventCursor = 0;

    public GameSessionWatcher(UserManager userManager, UUID userId, Game game, AtomicReference<GameSnapshot> lastStableGame, boolean isPlayer) {
        this.userManager = userManager;
        this.userId = userId;
        this.game = game;
        this.lastStableGame = lastStableGame;
        this.isPlayer = isPlayer;
    }

    public boolean init() {
        return init(true);
    }

    /**
     * @param sendNow send it or wait next tick, e.g. fill and flush, see GameController.startGame as example
     */
    public boolean init(boolean sendNow) {
        if (!killed) {
            Optional<User> user = userManager.getUser(userId);
            if (user.isPresent()) {
                // can be called outside of the game thread, e.g. user starts watching an already
                // running game — getGameView handles that by building from the last stable snapshot
                long startNanos = System.nanoTime();
                long viewStartNanos = startNanos;
                boolean onGameThread = ThreadUtils.isRunGameThread();
                logger.info(String.format(
                        "Watcher init start: game=%s, userId=%s, isPlayer=%s, onGameThread=%s, turn=%s, step=%s, thread=%s",
                        game.getId(),
                        userId,
                        isPlayer,
                        onGameThread,
                        game.getTurnNum(),
                        game.getTurnStepType(),
                        Thread.currentThread().getName()
                ));
                GameView gameView = getGameView();
                long viewMs = (System.nanoTime() - viewStartNanos) / 1_000_000;
                ClientCallback call = new ClientCallback(ClientCallbackMethod.GAME_INIT, game.getId(), gameView);
                if (sendNow) {
                    user.get().fireCallback(call);
                } else {
                    user.get().addCallback(call);
                }
                long totalMs = (System.nanoTime() - startNanos) / 1_000_000;
                logger.info(String.format(
                        "Watcher init complete: game=%s, userId=%s, isPlayer=%s, onGameThread=%s, viewMs=%d, totalMs=%d, turn=%s, step=%s, thread=%s",
                        game.getId(),
                        userId,
                        isPlayer,
                        onGameThread,
                        viewMs,
                        totalMs,
                        game.getTurnNum(),
                        game.getTurnStepType(),
                        Thread.currentThread().getName()
                ));
                return true;
            }
        }
        return false;
    }

    /**
     * Sends queued messages in a separate thread, a caller is not blocked
     */
    public void flushCallbacks() {
        if (!killed) {
            userManager.getUser(userId).ifPresent(User::flushCallbacksQueue);
        }
    }

    public void update() {
        if (!killed) {
            userManager.getUser(userId).ifPresent(user -> user.fireCallback(
                gameCallbackWithBridgeEvents(ClientCallbackMethod.GAME_UPDATE, getGameView())));
        }

    }

    public void inform(final String message) {
        inform(message, true);
    }

    /**
     * @param message additional text to show in feedback panel after update the battlefield
     * @param sendNow send it or wait next tick, e.g. fill and flush, see GameController.startGame as example
     */
    public void inform(final String message, boolean sendNow) {
        if (!killed) {
            userManager.getUser(userId).ifPresent(user -> {
                ClientCallback call = gameCallbackWithBridgeEvents(ClientCallbackMethod.GAME_UPDATE_AND_INFORM,
                        new GameClientMessage(getGameView(), null, message));
                if (sendNow) {
                    user.fireCallback(call);
                } else {
                    user.addCallback(call);
                }
            });
        }
    }

    public void informPersonal(final String message) {
        if (!killed) {
            userManager.getUser(userId).ifPresent(user -> user.fireCallback(new ClientCallback(ClientCallbackMethod.GAME_INFORM_PERSONAL, game.getId(), new GameClientMessage(getGameView(), null, message))));
        }

    }

    public void gameOver(final String message) {
        if (!killed) {
            userManager.getUser(userId).ifPresent(user -> {
                user.removeGameWatchInfo(game.getId());
                logger.info("Sending GAME_OVER to user " + user.getName() + " (userId=" + userId + ") for game " + game.getId());
                ClientCallback callback = new ClientCallback(ClientCallbackMethod.GAME_OVER, game.getId(),
                        new GameClientMessage(getGameView(), null, message));
                // Remoting can deliver GAME_OVER before an update that advanced the send cursor.
                // Include the full visible history once. The bridge deduplicates by event index.
                callback.setBridgeEvents(game.getBridgeEventsSince(0, getPlayerIdForBridgeEvents()));
                user.fireCallback(callback);
            });
            if (!userManager.getUser(userId).isPresent()) {
                logger.warn("GAME_OVER not sent - user not found for userId=" + userId + ", game=" + game.getId());
            }
        } else {
            logger.warn("GAME_OVER not sent - session killed for userId=" + userId + ", game=" + game.getId());
        }
    }

    /**
     * Cleanup if Session ends
     */
    public void cleanUp() {

    }

    public void gameError(final String message) {
        if (!killed) {
            // TODO: implement shared link here (store game state, full battlefield info, history/logs, etc with shared link to web page)
            userManager.getUser(userId).ifPresent(user -> user.fireCallback(new ClientCallback(ClientCallbackMethod.GAME_ERROR, game.getId(), message)));
        }
    }

    public void setKilled() {
        killed = true;
    }

    public GameView getGameView() {
        long startNanos = System.nanoTime();
        boolean onGameThread = ThreadUtils.isRunGameThread();

        GameView gameView = buildGameView(sourceGame -> {
            GameView view = new GameView(sourceGame.getState(), sourceGame, null, userId);
            processWatchedHands(sourceGame, userId, view);
            view.assignShortIdsToHands();
            return view;
        });

        long elapsedMs = (System.nanoTime() - startNanos) / 1_000_000;
        if (!onGameThread || (!isPlayer && elapsedMs >= 250)) {
            logger.info(String.format(
                    "Game view built: game=%s, userId=%s, isPlayer=%s, onGameThread=%s, elapsedMs=%d, turn=%s, step=%s, thread=%s",
                    game.getId(),
                    userId,
                    isPlayer,
                    onGameThread,
                    elapsedMs,
                    game.getTurnNum(),
                    game.getTurnStepType(),
                    Thread.currentThread().getName()
            ));
        }

        return gameView;
    }

    /**
     * Runs viewBuilder against a game copy that is safe to read on the current thread.
     *
     * Copying the live game is only safe on the game thread: an RPC thread copying a game
     * the game thread is concurrently mutating can throw ConcurrentModificationException or
     * produce a corrupt view (issue watcher-getgameview-off-thread-copy). Off the game
     * thread, copy the last stable snapshot published by GameController instead.
     * Snapshots are quiescent once published — nothing mutates them after the reference is
     * set, so copying one off-thread is safe. Sessions never publish: the copies here are
     * view-rendering sources, which GameView construction mutates.
     */
    protected GameView buildGameView(Function<Game, GameView> viewBuilder) {
        if (ThreadUtils.isRunGameThread()) {
            return viewBuilder.apply(copyForView(game));
        }
        GameSnapshot snapshot = lastStableGame.get();
        GameView gameView = viewBuilder.apply(copyForView(snapshot.game()));
        // restamp the seq captured at publish time so seq and board state stay coherent
        gameView.setGameSeq(snapshot.gameSeq());
        return gameView;
    }

    protected static void processWatchedHands(Game game, UUID userId, GameView gameView) {
        gameView.getWatchedHands().clear();
        for (Player player : game.getPlayers().values()) {
            if (player.hasUserPermissionToSeeHand(userId)) {
                gameView.getWatchedHands().put(player.getName(), new SimpleCardsView(player.getHand().getCards(game), true));
            }
        }
    }

    public GameEndView getGameEndView(UUID playerId, Table table) {
        return new GameEndView(game.getState(), game, playerId, table);
    }

    public boolean isPlayer() {
        return isPlayer;
    }

    protected ClientCallback gameCallbackWithBridgeEvents(ClientCallbackMethod method, Object data) {
        ClientCallback callback = new ClientCallback(method, game.getId(), data);
        callback.setBridgeEvents(fetchAndAdvanceBridgeEvents());
        return callback;
    }

    private List<BridgeLogEntry> fetchAndAdvanceBridgeEvents() {
        List<BridgeLogEntry> events = game.getBridgeEventsSince(bridgeEventCursor, getPlayerIdForBridgeEvents());
        if (!events.isEmpty()) {
            bridgeEventCursor = events.get(events.size() - 1).index() + 1;
        }
        return events;
    }

    protected UUID getPlayerIdForBridgeEvents() {
        return null;
    }

}
