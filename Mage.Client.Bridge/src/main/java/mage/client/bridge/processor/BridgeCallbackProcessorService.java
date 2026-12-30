package mage.client.bridge.processor;

import mage.client.bridge.PendingAction;
import mage.client.bridge.listener.BridgeCallbackIngressErrorHandler;
import mage.game.BridgeLogEntry;
import mage.interfaces.callback.ClientCallbackMethod;
import mage.remote.Session;
import mage.view.AbilityPickerView;
import mage.view.ChatMessage;
import mage.view.GameClientMessage;
import mage.view.GameView;
import mage.view.PlayerView;
import mage.view.TableClientMessage;
import mage.view.UserRequestMessage;
import org.apache.log4j.Logger;

import java.util.List;
import java.util.Objects;
import java.util.UUID;
import java.util.function.BiConsumer;
import java.util.function.BooleanSupplier;
import java.util.function.Consumer;
import java.util.function.Predicate;
import java.util.function.Supplier;

public final class BridgeCallbackProcessorService
        implements BridgeCallbackDispatcherContext, BridgeCallbackIngressErrorHandler {
    private final String username;
    private final String chatLogin;
    private final Logger logger;
    private final BridgeProcessorState processorState;
    private final Supplier<BridgeProcessor> processorSupplier;
    private final BridgeStartGameFlow startGame;
    private final Predicate<ClientCallbackMethod> actionableCallback;
    private final Supplier<Session> sessionSupplier;
    private final BooleanSupplier shouldLogBridgeEvents;
    private final BridgeCallbackBridgeEventLogger bridgeEventLogger;
    private final Consumer<String> errorLogger;
    private final Runnable advancePendingFlows;
    private final Runnable finishSingleGame;
    private final Runnable clearShortIds;
    private final BiConsumer<GameView, String> projectPublishedGameState;
    private final long chatDedupWindowMs;

    public BridgeCallbackProcessorService(
            String username,
            String chatLogin,
            Logger logger,
            BridgeProcessorState processorState,
            Supplier<BridgeProcessor> processorSupplier,
            BridgeStartGameFlow startGame,
            Predicate<ClientCallbackMethod> actionableCallback,
            Supplier<Session> sessionSupplier,
            BooleanSupplier shouldLogBridgeEvents,
            BridgeCallbackBridgeEventLogger bridgeEventLogger,
            Consumer<String> errorLogger,
            Runnable advancePendingFlows,
            Runnable finishSingleGame,
            Runnable clearShortIds,
            BiConsumer<GameView, String> projectPublishedGameState,
            long chatDedupWindowMs) {
        this.username = username;
        this.logger = logger;
        this.processorState = processorState;
        this.processorSupplier = processorSupplier;
        this.chatLogin = chatLogin;
        this.startGame = startGame;
        this.actionableCallback = actionableCallback;
        this.sessionSupplier = sessionSupplier;
        this.shouldLogBridgeEvents = shouldLogBridgeEvents;
        this.bridgeEventLogger = bridgeEventLogger;
        this.errorLogger = errorLogger;
        this.advancePendingFlows = advancePendingFlows;
        this.finishSingleGame = finishSingleGame;
        this.clearShortIds = clearShortIds;
        this.projectPublishedGameState = projectPublishedGameState;
        this.chatDedupWindowMs = chatDedupWindowMs;
    }

    @Override
    public void recordPushedBridgeEvents(List<BridgeLogEntry> events) {
        processorState.gameLogState().recordFetchedBridgeEvents(events);
    }

    @Override
    public String nonCurrentGameCallbackIgnoreReason(BridgeCallbackEvent event) {
        UUID callbackGameId = event.objectId();
        ClientCallbackMethod method = event.method();
        BridgeGameState state = processorState.gameState();
        // A match summary can precede GAME_OVER. Only GAME_OVER carries the
        // final view and remaining history. Connection loss is signaled separately.
        if (method == ClientCallbackMethod.END_GAME_INFO) {
            return "match_info";
        }
        if (state.keepAliveAfterGame()) {
            if (method == ClientCallbackMethod.START_GAME || method == ClientCallbackMethod.JOINED_TABLE) {
                UUID tableId = method == ClientCallbackMethod.JOINED_TABLE
                    ? callbackGameId : ((TableClientMessage) event.data()).getCurrentTableId();
                return startGame != null && startGame.expects(tableId) ? null : "unexpected_table:" + tableId;
            }
            if (method == ClientCallbackMethod.CHATMESSAGE) {
                return callbackGameId != null && callbackGameId.equals(state.currentChatId()) ? null : "stale_chat";
            }
            if (method == ClientCallbackMethod.USER_REQUEST_DIALOG) {
                UUID requestedGame = ((UserRequestMessage) event.data()).getGameId();
                if (!state.isCurrentActiveGame(callbackGameId) || !callbackGameId.equals(requestedGame)) {
                    return "stale_user_request";
                }
            }
        }
        if (callbackGameId == null) {
            return null;
        }

        boolean gameScoped = actionableCallback.test(method)
                || method == ClientCallbackMethod.GAME_INIT
                || method == ClientCallbackMethod.GAME_ERROR
                || method == ClientCallbackMethod.GAME_INFORM_PERSONAL
                || method == ClientCallbackMethod.GAME_OVER
                || method == ClientCallbackMethod.GAME_UPDATE
                || method == ClientCallbackMethod.GAME_UPDATE_AND_INFORM;
        if (!gameScoped) {
            return null;
        }

        UUID gameId = state.currentGameId();
        if (gameId == null) {
            return "no_current_game_id";
        }
        if (!gameId.equals(callbackGameId)) {
            return "non_current_game";
        }
        if (!state.isCurrentActiveGame(callbackGameId)) {
            return "inactive_game";
        }
        return null;
    }

    @Override
    public void logCallbackReceived(UUID callbackGameId, ClientCallbackMethod method, String ignoreReason) {
        String summary = summarizeCallbackContext(callbackGameId, ignoreReason);
        logger.debug("[" + username + "] Callback received: " + method + " (" + summary + ")");
        // A warm client's per-game log belongs to the active seat. Keep late
        // callback diagnostics on the process logger, outside the next game.
        if (ignoreReason == null || !processorState.gameState().keepAliveAfterGame()) {
            bridgeEventLogger.logBridgeEvent("CALLBACK_RECEIVED", callbackGameId, method.name() + " | " + summary);
        }
    }

    @Override
    public boolean shouldIgnoreNonCurrentGameCallback(
            UUID callbackGameId,
            ClientCallbackMethod method,
            String ignoreReason) {
        if (ignoreReason == null) {
            return false;
        }

        String warnMessage;
        if ("no_current_game_id".equals(ignoreReason)) {
            warnMessage = "Ignoring " + method + " for game " + callbackGameId + " (no currentGameId)";
        } else if ("non_current_game".equals(ignoreReason)) {
            warnMessage = "Ignoring " + method + " for non-current game " + callbackGameId
                + " (currentGameId=" + processorState.gameState().currentGameId() + ")";
        } else if ("inactive_game".equals(ignoreReason)) {
            warnMessage = "Ignoring " + method + " for inactive game " + callbackGameId
                + " (not the current active game)";
        } else {
            warnMessage = "Ignoring " + method + " for game " + callbackGameId
                + " (reason=" + ignoreReason + ")";
        }
        // Lobby chat and match summaries are expected on a shared connection.
        if ("stale_chat".equals(ignoreReason) || "match_info".equals(ignoreReason)) {
            logger.debug("[" + username + "] " + warnMessage);
        } else {
            logger.warn("[" + username + "] " + warnMessage);
        }
        if (!processorState.gameState().keepAliveAfterGame()) {
            bridgeEventLogger.logBridgeEvent(
                "CALLBACK_IGNORED",
                callbackGameId,
                method.name() + " | " + summarizeCallbackContext(callbackGameId, ignoreReason)
            );
        }
        return true;
    }

    @Override
    public void recordCallbackArrival(ClientCallbackMethod method) {
        processorState.gameState().recordCallbackArrival(actionableCallback.test(method));
    }

    @Override
    public BridgeActionableCallbackOutcome createActionableOutcome(ClientCallbackMethod method) {
        return new BridgeRecordedActionableCallbackOutcome(
            method,
            logger,
            username,
            summary -> bridgeEventLogger.logBridgeEvent(
                "CALLBACK_OUTCOME",
                processorState.gameState().currentGameId(),
                summary
            )
        );
    }

    @Override
    public boolean shouldLogBridgeEvents() {
        return shouldLogBridgeEvents.getAsBoolean();
    }

    @Override
    public String buildBridgeStateSummary() {
        GameView gameView = processorState.gameState().lastGameView();
        if (gameView == null) {
            return null;
        }
        var summary = new StringBuilder();
        summary.append("T").append(processorState.gameState().currentRound());
        if (gameView.getPhase() != null) {
            summary.append(" ").append(gameView.getPhase());
        }
        summary.append(" | ");
        UUID gameId = processorState.gameState().currentGameId();
        UUID myPlayerId = processorState.gameState().playerIdForGame(gameId);
        for (PlayerView player : gameView.getPlayers()) {
            boolean isMe = player.getPlayerId().equals(myPlayerId);
            summary.append(player.getName());
            if (isMe) {
                summary.append("(me)");
            }
            summary.append(":").append(player.getLife()).append("hp");
            summary.append(",").append(player.getHandCount()).append("h");
            summary.append(",").append(player.getBattlefield() != null ? player.getBattlefield().size() : 0).append("bf");
            summary.append(" | ");
        }
        if (gameView.getMyHand() != null && !gameView.getMyHand().isEmpty()) {
            summary.append("Hand:[");
            boolean first = true;
            for (var card : gameView.getMyHand().values()) {
                if (!first) {
                    summary.append(",");
                }
                summary.append(card.getDisplayName());
                first = false;
            }
            summary.append("]");
        }
        return summary.toString();
    }

    @Override
    public void logBridgeEvent(ClientCallbackMethod method, UUID gameId, String summary) {
        bridgeEventLogger.logBridgeEvent(method.name(), gameId, summary);
    }

    @Override
    public void storePendingAction(UUID gameId, ClientCallbackMethod method, Object data) {
        String message = extractMessage(data);
        int gameSeq = 0;
        GameView gameView = extractGameView(data);
        PendingAction newAction = new PendingAction(gameId, method, data, message, gameSeq);
        PendingAction replacedAction;
        boolean projectedNewAction = false;
        if (gameView != null) {
            gameSeq = gameView.getGameSeq();
            newAction = new PendingAction(gameId, method, data, message, gameSeq);
            replacedAction = processorState.decisionState().replacePendingActionWithoutNotify(newAction);
            projectedNewAction = updateLastGameView(gameView, "storePendingAction:" + method.name());
        } else {
            replacedAction = processorState.decisionState().replacePendingAction(newAction);
        }
        if (!projectedNewAction) {
            processorState.decisionState().notifyPendingActionChanged();
        }
        if (replacedAction != null) {
            String summary = "old=" + summarizePendingAction(replacedAction)
                + ",new=" + summarizePendingAction(newAction);
            logger.warn("[" + username + "] Pending action replaced: " + summary);
            bridgeEventLogger.logBridgeEvent("PENDING_ACTION_REPLACED", gameId, summary);
        }
        logger.debug("[" + username + "] Stored pending action: " + method + " - " + message);
        advancePendingFlows.run();
    }

    @Override
    public void handleStartGame(UUID gameId, Object data) {
        TableClientMessage message = (TableClientMessage) data;
        UUID playerId = message.getPlayerId();
        Session session = sessionSupplier.get();
        if (!session.joinGame(gameId)) {
            throw new IllegalStateException("Failed to join game " + gameId);
        }

        // Callbacks sent during joinGame are queued behind this one. A rejected
        // join must never leave an active game that cannot confirm a concession.
        processorState.gameState().activateGame(gameId, playerId);
        clearShortIds.run();
        session.getGameChatId(gameId).ifPresent(chatId -> {
            processorState.gameState().setCurrentChatId(gameId, chatId);
            session.joinChat(chatId);
            logger.info("[" + username + "] Joined game chat: " + chatId);
        });

        logger.info("[" + username + "] Game started: gameId=" + gameId + ", playerId=" + playerId);
        if (startGame != null) {
            startGame.complete(gameId);
        }
    }

    @Override
    public void handleGameInit(Object data) {
        GameView gameView = (GameView) data;
        updateLastGameView(gameView, "GAME_INIT");
        logger.info("[" + username + "] Game initialized: " + gameView.getPlayers().size() + " players");
    }

    @Override
    public void logGameState(Object data) {
        GameView gameView = extractGameView(data);
        if (gameView != null) {
            // A loss can end this seat's game while two or more opponents keep playing.
            // With fewer survivors, wait for GAME_OVER to publish the final sequence and history.
            if (updateLastGameView(gameView, "GAME_UPDATE") && lostGame(gameView)
                    && gameView.getPlayers().stream().filter(p -> !p.hasLost() && !p.hasLeft()).count() > 1) {
                processorState.gameState().markPlayerDead();
                advancePendingFlows.run();
            }
            logger.debug("[" + username + "] Game update: turn " + gameView.getTurn()
                    + ", phase " + gameView.getPhase() + ", active player " + gameView.getActivePlayerName());
            return;
        }
        if (data instanceof GameClientMessage message) {
            logger.debug("[" + username + "] Game inform: " + message.getMessage());
        }
    }

    private static boolean lostGame(GameView view) {
        var player = view.getMyPlayer();
        return player != null && player.hasLost();
    }

    @Override
    public void handleGameOver(UUID gameId, Object data) {
        GameClientMessage message = (GameClientMessage) data;
        GameView gameView = Objects.requireNonNull(message.getGameView(), "GAME_OVER requires a final view");
        updateLastGameView(gameView, "handleGameOver");
        if (lostGame(gameView)) {
            processorState.gameState().markPlayerDead();
        }
        processorState.gameState().clearActiveGame(gameId);
        processorState.decisionState().replacePendingAction(null);
        UUID chatId = processorState.gameState().clearCurrentChatId(gameId);
        if (chatId != null) {
            sessionSupplier.get().leaveChat(chatId);
        }
        logger.info("[" + username + "] Game over: " + message.getMessage());

        if (processorState.gameState().keepAliveAfterGame()) {
            logger.info("[" + username + "] Game ended (keepAlive mode, staying connected)");
        } else {
            finishSingleGame.run();
        }
        advancePendingFlows.run();
    }

    @Override
    public void handleChatMessage(Object data) {
        if (data instanceof ChatMessage chatMessage) {
            if (chatMessage.getMessageType() == ChatMessage.MessageType.TALK) {
                String user = chatMessage.getUsername();
                String message = chatMessage.getMessage();
                if (user != null && message != null && !message.isEmpty()) {
                    processorState.gameLogState().recordTalkMessage(
                        chatLogin,
                        user,
                        message,
                        System.currentTimeMillis(),
                        chatDedupWindowMs
                    );
                }
            }
            logger.debug("[" + username + "] Chat: " + chatMessage.getMessage());
            return;
        }
        logEvent(ClientCallbackMethod.CHATMESSAGE, data);
    }

    @Override
    public void logEvent(ClientCallbackMethod method, Object data) {
        logger.debug("[" + username + "] Event: " + method + " - " + data);
    }

    @Override
    public void handleUserRequestDialog(Object data) {
        UserRequestMessage request = (UserRequestMessage) data;
        if (request.getButton1Action() == mage.constants.PlayerAction.ADD_PERMISSION_TO_SEE_HAND_CARDS) {
            logger.info("[" + username + "] Auto-granting hand permission to " + request.getRelatedUserName());
            sessionSupplier.get().sendPlayerAction(
                mage.constants.PlayerAction.ADD_PERMISSION_TO_SEE_HAND_CARDS,
                request.getGameId(),
                request.getRelatedUserId()
            );
            return;
        }
        logger.debug("[" + username + "] Ignoring user request dialog: " + request.getTitle());
    }

    @Override
    public void logUnhandledCallback(ClientCallbackMethod method) {
        logger.debug("[" + username + "] Unhandled callback: " + method);
    }

    @Override
    public void handleProcessorCallbackException(ClientCallbackMethod method, Exception e, boolean actionable) {
        handleCallbackIngressException(method, e, actionable);
    }

    @Override
    public void handleCallbackIngressException(ClientCallbackMethod method, Exception exception, boolean actionable) {
        if (method == ClientCallbackMethod.START_GAME && startGame != null) {
            startGame.fail(exception);
        }
        errorLogger.accept("Error handling callback " + method + ": " + exception.getMessage());
        logger.debug("[" + username + "] Callback error stack trace", exception);
        if (!actionable) {
            return;
        }
        logger.error("[" + username + "] CRITICAL: Actionable callback " + method
                + " dropped due to exception — declaring player dead to prevent hang");
        processorState.gameState().markPlayerDead();
        try {
            processorSupplier.get().submit(BridgeCommand.of(() -> {
                advancePendingFlows.run();
                return null;
            }));
        } catch (IllegalStateException ignored) {
            // Processor is already gone; there is nothing left to wake.
        }
    }

    private boolean updateLastGameView(GameView gameView, String source) {
        boolean updated = processorState.gameState().updateLastGameView(gameView, source, logger, username);
        if (updated) {
            processorState.interactionState().advanceTurn(gameView);
            projectPublishedGameState.accept(gameView, source);
        }
        return updated;
    }

    private String summarizeCallbackContext(UUID callbackGameId, String ignoreReason) {
        PendingAction action = processorState.decisionState().pendingAction();
        boolean callbackActive = callbackGameId != null && processorState.gameState().isCurrentActiveGame(callbackGameId);
        var summary = new StringBuilder();
        summary.append("callbackGameId=").append(callbackGameId);
        summary.append(",currentGameId=").append(processorState.gameState().currentGameId());
        summary.append(",callbackActive=").append(callbackActive);
        summary.append(",pendingAction=").append(summarizePendingAction(action));
        if (ignoreReason != null) {
            summary.append(",ignoreReason=").append(ignoreReason);
        }
        return summary.toString();
    }

    private static String summarizePendingAction(PendingAction action) {
        if (action == null) {
            return "none";
        }
        return "method=" + action.method().name()
            + ",gameId=" + action.gameId()
            + ",gameSeq=" + action.gameSeq()
            + ",message=" + abbreviateForLog(action.message(), 120);
    }

    private static String abbreviateForLog(String value, int maxChars) {
        if (value == null) {
            return "null";
        }
        String normalized = value.replace('\n', ' ').replace('\r', ' ');
        if (normalized.length() <= maxChars) {
            return normalized;
        }
        return normalized.substring(0, Math.max(0, maxChars - 3)) + "...";
    }

    private static GameView extractGameView(Object data) {
        if (data instanceof GameView gameView) {
            return gameView;
        }
        if (data instanceof GameClientMessage message) {
            return message.getGameView();
        }
        if (data instanceof AbilityPickerView picker) {
            return picker.getGameView();
        }
        return null;
    }

    private static String extractMessage(Object data) {
        if (data instanceof GameClientMessage message) {
            if (message.getMessage() != null) {
                return message.getMessage();
            }
            if (message.getChoice() != null && message.getChoice().getMessage() != null) {
                return message.getChoice().getMessage();
            }
        } else if (data instanceof AbilityPickerView picker) {
            return picker.getMessage();
        }
        return "";
    }
}
