package mage.client.observer;

import com.google.gson.Gson;
import com.google.gson.JsonObject;
import mage.MageException;
import mage.cards.decks.DeckCardLists;
import mage.cards.decks.importer.DeckImporter;
import mage.client.MageFrame;
import mage.client.MagePane;
import mage.client.SessionHandler;
import mage.client.game.GamePane;
import mage.client.preference.MagePreferences;
import mage.client.util.AiPuppeteerConfig;
import mage.client.util.IgnoreList;
import mage.constants.*;
import mage.game.match.MatchOptions;
import mage.interfaces.WatchResult;
import mage.remote.Connection;
import mage.view.TableView;
import org.apache.log4j.Logger;

import javax.swing.*;
import java.awt.*;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.IOException;
import java.lang.reflect.Field;
import java.net.SocketException;
import java.nio.file.Paths;
import java.util.UUID;

/**
 * observer-optimized MageFrame that uses ObserverGamePane for watching games.
 * Skips the lobby UI and supports auto-watching a table via command-line args.
 */
public class ObserverMageFrame extends MageFrame implements ObserverHealthServer.Tables {

    private static final Logger LOGGER = Logger.getLogger(ObserverMageFrame.class);
    private static final int MAX_RECONNECT_ATTEMPTS = 5;
    private static final int[] RECONNECT_BACKOFF_MS = {2000, 4000, 8000, 16000, 30000};
    private static final boolean NO_WINDOW = Boolean.getBoolean("xmage.observer.noWindow");
    private static final String GIT_BRANCH = getGitBranch();
    private ObserverHealthServer healthServer;
    private String titlePrefix = GIT_BRANCH != null ? "[" + GIT_BRANCH + "] " : "";

    /**
     * Get the current git branch name, or null if not in a git repo.
     */
    private static String getGitBranch() {
        try {
            Process process = new ProcessBuilder("git", "rev-parse", "--abbrev-ref", "HEAD")
                    .redirectErrorStream(true)
                    .start();
            try (BufferedReader reader = new BufferedReader(
                    new InputStreamReader(process.getInputStream()))) {
                String branch = reader.readLine();
                int exitCode = process.waitFor();
                if (exitCode == 0 && branch != null && !branch.isEmpty()) {
                    return branch.trim();
                }
            }
        } catch (Exception e) {
            // Not in a git repo or git not available - that's fine
        }
        return null;
    }

    public ObserverMageFrame(long startNanos) throws MageException {
        super(startNanos);
        // Hide toolbar after initialization
        SwingUtilities.invokeLater(this::hideToolbar);
    }

    void setHealthServer(ObserverHealthServer healthServer) {
        if (healthServer == null) {
            throw new IllegalArgumentException("Observer health server cannot be null");
        }
        if (this.healthServer != null && this.healthServer != healthServer) {
            throw new IllegalStateException("Observer health server already initialized");
        }
        this.healthServer = healthServer;
    }

    /**
     * Hide the main application toolbar since observer spectators don't need it.
     */
    private void hideToolbar() {
        try {
            Field toolbarField = MageFrame.class.getDeclaredField("mageToolbar");
            toolbarField.setAccessible(true);
            JToolBar toolbar = (JToolBar) toolbarField.get(this);
            if (toolbar != null) {
                toolbar.setVisible(false);
            }
        } catch (NoSuchFieldException | IllegalAccessException e) {
            // Log but don't fail - toolbar visibility is not critical
            System.err.println("Failed to hide toolbar: " + e.getMessage());
        }
    }

    /**
     * Intercept native peer creation so the window is positioned offscreen
     * before the WM ever sees it. MageFrame's constructor calls pack() inside
     * initComponents(), which triggers addNotify() — by that point the WM on
     * tiling/aggressive Linux desktops (i3, sway, KDE, etc.) will map and
     * focus the window. Positioning it here ensures it's offscreen from birth.
     */
    @Override
    public void addNotify() {
        if (NO_WINDOW) {
            setLocation(-10000, -10000);
        }
        super.addNotify();
    }

    /**
     * Prevent the WM maximize hint from stealing focus.
     * MageFrame's constructor calls setExtendedState(MAXIMIZED_BOTH), which
     * on X11/Wayland causes the WM to focus and raise the window. Strip the
     * maximize bits and set explicit screen-sized bounds instead — the window
     * fills the screen without triggering WM focus-steal behavior.
     */
    @Override
    public void setExtendedState(int state) {
        if (NO_WINDOW) {
            // Don't maximize — prevents the WM from mapping the window.
            return;
        }
        if ((state & MAXIMIZED_BOTH) != 0) {
            // Set bounds explicitly instead of requesting WM maximize.
            GraphicsEnvironment ge = GraphicsEnvironment.getLocalGraphicsEnvironment();
            setBounds(ge.getMaximumWindowBounds());
            state &= ~MAXIMIZED_BOTH;
            if (state == 0) {
                return;
            }
        }
        super.setExtendedState(state);
    }

    /**
     * Prevent the observer window from ever stealing OS focus.
     * The parent MageFrame or Swing internals may call toFront() during game
     * events — override it to be a no-op so we never yank focus from the user.
     */
    @Override
    public void toFront() {
        // Intentionally empty — observer should never steal focus
    }

    /**
     * Override setTitle to always add our prefix.
     * This intercepts all title changes from MageFrame.setWindowTitle().
     */
    @Override
    public void setTitle(String title) {
        if (title != null && titlePrefix != null && !title.startsWith(titlePrefix)) {
            super.setTitle(titlePrefix + title);
        } else {
            super.setTitle(title);
        }
    }

    /**
     * Set the game name to display in the window title (e.g. "Player1 vs Player2").
     */
    public void setGameName(String gameName) {
        String oldPrefix = this.titlePrefix;
        String branchPart = GIT_BRANCH != null ? "[" + GIT_BRANCH + "] " : "";
        this.titlePrefix = gameName + " " + branchPart;
        // Strip old prefix from current title and re-apply with new prefix
        String currentTitle = getTitle();
        if (currentTitle != null && currentTitle.startsWith(oldPrefix)) {
            currentTitle = currentTitle.substring(oldPrefix.length());
        }
        super.setTitle(titlePrefix + currentTitle);
    }

    /** Interactive observers reconnect automatically. A golden run owns one connection. */
    @Override
    public void disconnected(boolean askToReconnect, boolean keepMySessionActive) {
        LOGGER.info("Disconnected (askToReconnect=" + askToReconnect + ", keepSession=" + keepMySessionActive + ")");

        SessionHandler.disconnect(false, keepMySessionActive);

        if (!askToReconnect) {
            return;
        }
        if (healthServer != null) {
            LOGGER.error("keepAlive observer lost its XMage connection");
            System.exit(1);
        }

        Thread reconnectThread = new Thread(() -> {
            for (int i = 0; i < MAX_RECONNECT_ATTEMPTS; i++) {
                int backoffMs = RECONNECT_BACKOFF_MS[i];
                LOGGER.info("Reconnect attempt " + (i + 1) + "/" + MAX_RECONNECT_ATTEMPTS + " in " + backoffMs + "ms...");
                try {
                    Thread.sleep(backoffMs);
                } catch (InterruptedException e) {
                    LOGGER.info("Interrupted during reconnect backoff");
                    return;
                }

                Connection connection = buildConnectionFromPreferences();
                if (MageFrame.connect(connection)) {
                    LOGGER.info("Reconnected successfully on attempt " + (i + 1));
                    SwingUtilities.invokeLater(this::prepareAndShowServerLobby);
                    return;
                }
                LOGGER.warn("Reconnect attempt " + (i + 1) + " failed: " + SessionHandler.getLastConnectError());
            }
            LOGGER.error("All " + MAX_RECONNECT_ATTEMPTS + " reconnect attempts failed — giving up");
        }, "ObserverReconnect");
        reconnectThread.setDaemon(true);
        reconnectThread.start();
    }

    private Connection buildConnectionFromPreferences() {
        Connection connection = new Connection();
        connection.setUsername(MagePreferences.getLastServerUser());
        connection.setPassword(MagePreferences.getLastServerPassword());
        connection.setHost(MagePreferences.getLastServerAddress());
        connection.setPort(MagePreferences.getLastServerPort());
        String allMAC = "";
        try {
            allMAC = Connection.getMAC();
        } catch (SocketException ignored) {
        }
        connection.setUserIdStr(System.getProperty("user.name") + ":" + System.getProperty("os.name") + ":" + MagePreferences.getUserNames() + ":" + allMAC);
        connection.setProxyType(Connection.ProxyType.NONE);
        setUserPrefsToConnection(connection);
        return connection;
    }

    /**
     * Suppress popup dialogs — the observer is an unattended recording client.
     * Without this, transient errors (e.g. reconnect failures) show modal Swing
     * dialogs that block the EDT and require manual dismissal.
     */
    @Override
    public void showMessage(String message) {
        LOGGER.warn("Suppressed dialog: " + message);
    }

    @Override
    public void showError(String message) {
        LOGGER.error("Suppressed error dialog: " + message);
    }

    /**
     * Override watchGame to use ObserverGamePane instead of GamePane.
     */
    @Override
    public void watchGame(UUID currentTableId, UUID parentTableId, UUID gameId) {
        ObserverGame game = null;
        if (healthServer != null) {
            game = healthServer.gameForWatch(currentTableId, gameId);
            if (game == null) {
                LOGGER.info("Ignoring delayed watch for table " + currentTableId + ", game " + gameId);
                return;
            }
        }
        // Check if we're already watching this game
        for (Component component : getDesktop().getComponents()) {
            if (component instanceof ObserverGamePane ogp
                    && ogp.getGameId().equals(gameId)) {
                setActive((MagePane) component);
                return;
            }
            // Also check for regular GamePane in case it was created elsewhere
            if (component instanceof GamePane gp
                    && gp.getGameId().equals(gameId)) {
                setActive((MagePane) component);
                return;
            }
        }

        // Create observer game pane
        ObserverGamePane gamePane = new ObserverGamePane(game);
        getDesktop().add(gamePane, JLayeredPane.DEFAULT_LAYER);
        gamePane.setVisible(true);
        gamePane.watchGame(currentTableId, parentTableId, gameId);
        setActive(gamePane);

        // Start recording if configured via system property
        String recordPath = System.getProperty("xmage.observer.record");
        if (recordPath != null && !recordPath.isEmpty()) {
            // Delay recording start to allow the panel to fully render
            SwingUtilities.invokeLater(() -> {
                LOGGER.info("Starting recording to: " + recordPath);
                gamePane.startRecording(Paths.get(recordPath));
            });
        }
    }

    /**
     * Override to initialize lobby (for AI puppeteer game creation) but keep it hidden.
     * The parent method initializes TablesPane which handles auto-start in AI puppeteer mode.
     */
    @Override
    public void prepareAndShowServerLobby() {
        // Call parent to initialize TablesPane (needed for AI puppeteer game creation)
        super.prepareAndShowServerLobby();

        // Then immediately hide the lobby
        LOGGER.info("Observer mode: hiding lobby UI");
        hideServerLobby();

        // In keepAlive mode, signal readiness after lobby init (connection is established)
        if (Boolean.getBoolean("xmage.observer.keepAlive")) {
            LOGGER.info("keepAlive: lobby initialized, ready for commands");
            if (healthServer != null) {
                healthServer.signalLobbyReady();
            }
        }
    }

    /**
     * Set this instance as the MageFrame singleton using reflection.
     * This is necessary because MageFrame.instance is private.
     */
    public static void setInstance(MageFrame frame) {
        try {
            Field instanceField = MageFrame.class.getDeclaredField("instance");
            instanceField.setAccessible(true);
            instanceField.set(null, frame);
        } catch (NoSuchFieldException | IllegalAccessException e) {
            throw new RuntimeException("Failed to set MageFrame instance via reflection", e);
        }
    }

    /** Stdin only controls the process lifetime. Table commands are acknowledged over HTTP. */
    public void startKeepAliveLoop() {
        if (healthServer == null) {
            throw new IllegalStateException("A keepAlive observer requires a health port");
        }
        healthServer.signalKeepAliveReady(this);
        Thread.ofPlatform().daemon().name("Observer-KeepAlive-Stdin").start(() -> {
            try {
                if (System.in.read() != -1) {
                    throw new IOException("Unexpected data on the observer lifetime pipe");
                }
            } catch (IOException e) {
                LOGGER.error("keepAlive: stdin read error", e);
                System.exit(1);
            }
            LOGGER.info("keepAlive: stdin closed, exiting");
            System.exit(0);
        });
    }

    @Override
    public UUID createTable(JsonObject cmd) throws Exception {
        AiPuppeteerConfig config = new Gson().fromJson(cmd.get("playersConfig"), AiPuppeteerConfig.class);
        return createGameTable(
                SessionHandler.getSession().getMainRoomId(), config,
                cmd.get("gameDir").getAsString(), cmd.get("choosingPlayer").getAsString(),
                cmd.get("skipInitShuffling").getAsBoolean(), cmd.get("winsNeeded").getAsInt()
        );
    }

    @Override
    public void startMatch(UUID tableId) {
        if (!SessionHandler.startMatch(SessionHandler.getSession().getMainRoomId(), tableId)) {
            throw new IllegalStateException("Failed to start table " + tableId);
        }
    }

    @Override
    public void watchTable(UUID tableId) {
        WatchResult result = SessionHandler.watchTable(SessionHandler.getSession().getMainRoomId(), tableId);
        if (!result.isSuccess()) {
            throw new IllegalStateException("watchTable failed for table " + tableId + ": " + result.getFailReason());
        }
    }

    @Override
    public void finishTable(ObserverGame game) throws Exception {
        // The health server disarms watch callbacks before draining the EDT.
        SwingUtilities.invokeAndWait(() -> {
            for (Component component : getDesktop().getComponents()) {
                if (component instanceof ObserverGamePane pane && pane.getGameId().equals(game.gameId)) {
                    pane.removeGame();
                }
            }
        });
        if (game.ended.isCompletedExceptionally()) {
            SessionHandler.removeTable(SessionHandler.getSession().getMainRoomId(), game.tableId);
        }
        LOGGER.info("keepAlive: released table " + game.tableId + " in " + game.directory);
    }

    /**
     * Create a game table directly via SessionHandler.
     * Replicates the essential logic from TablesPanel.createConfiguredAiPuppeteerGame()
     * but uses explicit parameters instead of environment variables.
     */
    private UUID createGameTable(
            UUID roomId,
            AiPuppeteerConfig config,
            String gameDir,
            String choosingPlayer,
            boolean skipInitShuffling,
            int winsNeeded
    ) throws Exception {
        int numPlayers = config.getPlayers().size();
        String gameTypeStr = config.getGameType();
        String deckTypeStr = config.getDeckType();

        MatchOptions options = new MatchOptions("AI Puppeteer", gameTypeStr, numPlayers > 2);
        for (AiPuppeteerConfig.PlayerConfig player : config.getPlayers()) {
            options.getPlayerTypes().add(player.getPlayerType());
        }
        options.setDeckType(deckTypeStr);
        options.setAttackOption(MultiplayerAttackOption.MULTIPLE);
        options.setRange(RangeOfInfluence.ALL);
        options.setWinsNeeded(winsNeeded);
        options.setMatchTimeLimit(MatchTimeLimit.NONE);
        options.setMatchBufferTime(MatchBufferTime.NONE);
        if (skipInitShuffling) {
            options.setSkipInitShuffling(true);
        }
        if (choosingPlayer != null && !choosingPlayer.isEmpty()) {
            options.setChoosingPlayerName(choosingPlayer);
        }
        options.setFreeMulligans(gameTypeStr.toLowerCase().contains("commander") ? 1 : 0);
        options.setSkillLevel(SkillLevel.CASUAL);
        options.setRollbackTurnsAllowed(true);
        options.setQuitRatio(100);
        options.setMinimumRating(0);
        options.setSpectatorsAllowed(true);
        String serverAddress = SessionHandler.getSession().getServerHost();
        options.setBannedUsers(IgnoreList.getIgnoredUsers(serverAddress));
        options.setGameLogDir(gameDir);

        TableView table = SessionHandler.createTable(roomId, options);
        if (table == null) {
            throw new IllegalStateException("Failed to create table for " + gameDir);
        }
        UUID tableId = table.getTableId();
        LOGGER.info("keepAlive: created table " + tableId + " in " + gameDir);
        try {
            // Headless seats bring their own decks when they join.
            for (AiPuppeteerConfig.PlayerConfig bot : config.getBots()) {
                DeckCardLists deck = DeckImporter.importDeckFromFile(bot.deck, false);
                if (!SessionHandler.joinTable(roomId, tableId, bot.name, bot.getPlayerType(), 1, deck, "")) {
                    throw new IllegalStateException("Failed to join bot " + bot.name + " at " + tableId);
                }
            }
            return tableId;
        } catch (Exception e) {
            SessionHandler.removeTable(roomId, tableId);
            throw e;
        }
    }
}
