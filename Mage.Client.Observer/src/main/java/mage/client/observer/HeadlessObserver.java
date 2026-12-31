package mage.client.observer;

import mage.interfaces.MageClient;
import mage.interfaces.callback.ClientCallback;
import mage.players.net.UserData;
import mage.remote.Connection;
import mage.remote.Session;
import mage.remote.SessionImpl;
import mage.utils.MageVersion;
import org.apache.log4j.Logger;

import java.io.IOException;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.function.Consumer;

/** One XMage connection owns tables, receives spectator callbacks and never opens a desktop. */
final class HeadlessObserver implements MageClient {
    private static final Logger LOGGER = Logger.getLogger(HeadlessObserver.class);
    private static final MageVersion VERSION = new MageVersion(HeadlessObserver.class);
    private static final int PING_INTERVAL_SECONDS = 20; // Same cadence as the bridge and desktop clients.

    private final ObserverHealthServer server;
    private final Session session;
    private final CompletableFuture<Void> stopped = new CompletableFuture<>();
    private final ExecutorService callbacks = Executors.newSingleThreadExecutor();
    private final OrderedCallbacks ordered = new OrderedCallbacks(this::deliver);

    private HeadlessObserver(ObserverHealthServer server) {
        this.server = server;
        this.session = new SessionImpl(this);
    }

    static void run(ObserverHealthServer server, long startNanos) throws Exception {
        HeadlessObserver client = new HeadlessObserver(server);
        try (ExecutorService ignored = client.callbacks) {
            client.connect();
            try {
                server.signalReady(new ObserverTables(client.session));
                LOGGER.info(String.format(Locale.ROOT, "Client start up time: %.3f seconds",
                        (System.nanoTime() - startNanos) / 1e9));
                Thread.ofPlatform().daemon().name("Observer-Stdin").start(client::readLifetimePipe);
                awaitShutdown(client.session, client.stopped, PING_INTERVAL_SECONDS);
            } finally {
                try {
                    server.finishCurrentTable();
                } finally {
                    client.session.connectStop(false, false);
                }
            }
        }
    }

    // Receiving spectator callbacks does not renew the XMage session. Keep the
    // connection alive throughout long games and while waiting for the next table.
    static void awaitShutdown(Session session, CompletableFuture<Void> stopped, int pingSeconds)
            throws InterruptedException, ExecutionException {
        while (true) {
            try {
                stopped.get(pingSeconds, TimeUnit.SECONDS);
                return;
            } catch (TimeoutException elapsed) {
                session.ping();
            }
        }
    }

    private void connect() {
        Connection connection = new Connection();
        connection.setHost(requiredProperty("server"));
        connection.setPort(Integer.parseInt(requiredProperty("port")));
        connection.setUsername(requiredProperty("user"));
        connection.setPassword(requiredProperty("password"));
        connection.setProxyType(Connection.ProxyType.NONE);
        connection.setUserData(UserData.getDefaultUserDataView());
        if (!session.connectStart(connection)) {
            throw new IllegalStateException("Observer connection failed: " + session.getLastError());
        }
    }

    private static String requiredProperty(String suffix) {
        String key = "xmage.aiPuppeteer." + suffix;
        return Objects.requireNonNull(System.getProperty(key), "Missing " + key);
    }

    private void readLifetimePipe() {
        try {
            if (System.in.read() != -1) {
                throw new IOException("Unexpected data on the observer lifetime pipe");
            }
            stopped.complete(null);
        } catch (IOException failure) {
            stopped.completeExceptionally(failure);
        }
    }

    @Override
    public void onCallback(ClientCallback callback) {
        // Never make an RPC on the remoting thread. watchGame immediately sends GAME_INIT.
        callbacks.execute(() -> ordered.accept(callback));
    }

    private void deliver(ClientCallback callback) {
        ObserverGame game = server.currentGame();
        if (game != null) {
            try {
                game.handle(session, callback);
            } catch (RuntimeException failure) {
                game.fail(failure);
                LOGGER.error("Observer callback failed for " + game.tableId, failure);
            }
        }
    }

    // Session numbers every send from 1. Remoting delivers batches concurrently, so
    // GAME_OVER must wait for earlier chat and views even across batch boundaries.
    static final class OrderedCallbacks {
        private final Map<Integer, ClientCallback> pending = new HashMap<>();
        private final Consumer<ClientCallback> deliver;
        private int nextMessageId = 1;

        OrderedCallbacks(Consumer<ClientCallback> deliver) {
            this.deliver = deliver;
        }

        void accept(ClientCallback callback) {
            pending.put(callback.getMessageId(), callback);
            ClientCallback next;
            while ((next = pending.remove(nextMessageId)) != null) {
                nextMessageId++;
                deliver.accept(next);
            }
        }
    }

    @Override
    public void disconnected(boolean askToReconnect, boolean keepMySessionActive) {
        stopped.completeExceptionally(new IllegalStateException("Observer disconnected from XMage"));
    }

    @Override
    public void showError(String message) {
        stopped.completeExceptionally(new IllegalStateException(message));
    }

    @Override
    public void showMessage(String message) {
        LOGGER.info(message);
    }

    @Override
    public void connected(String message) {
        LOGGER.info("Observer connected: " + message);
    }

    @Override
    public void onNewConnection() {
        // The observer owns a single connection for its entire lifetime.
    }

    @Override
    public MageVersion getVersion() {
        return VERSION;
    }
}
