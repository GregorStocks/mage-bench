package mage.client.observer;

import com.google.gson.JsonObject;
import mage.remote.WorkerControl;
import org.junit.After;
import org.junit.Before;
import org.junit.Test;

import java.net.HttpURLConnection;
import java.nio.file.Path;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static mage.client.observer.ObserverHttpTestSupport.postJson;
import static mage.client.observer.ObserverHttpTestSupport.readBody;
import static org.junit.Assert.*;

public class ObserverHealthServerTest implements ObserverHealthServer.Tables {

    private ObserverHealthServer server;
    private volatile UUID tableId = UUID.randomUUID();
    private volatile UUID gameId = UUID.randomUUID();
    private volatile ObserverGame game;
    private final CountDownLatch watchEntered = new CountDownLatch(1);
    private volatile boolean signalWatch = true;
    private volatile String failure;
    private volatile int releases;

    @Before
    public void setUp() throws Exception {
        server = new ObserverHealthServer(new WorkerControl(ObserverHttpTestSupport.TOKEN));
        server.start();
    }

    @After
    public void tearDown() {
        server.close();
    }

    @Override
    public ObserverGame createTable(JsonObject request) {
        return new ObserverGame(Path.of(request.get("gameDir").getAsString()), tableId, false);
    }

    @Override
    public void startMatch(UUID tableId) {
        assertEquals(this.tableId, tableId);
    }

    @Override
    public void watchTable(UUID tableId) {
        game = server.currentGame();
        assertTrue(game.acceptsWatch(tableId, gameId));
        watchEntered.countDown();
        if (failure != null) {
            game.watching.completeExceptionally(new IllegalStateException(failure));
        } else if (signalWatch) {
            game.watching.complete(null);
        }
    }

    @Override
    public void finishTable(ObserverGame game) {
        assertNull(server.currentGame());
        releases++;
    }

    @Test
    public void everyWorkerEndpointRequiresTheServiceCredential() throws Exception {
        for (String path : new String[]{"/wait-for-commands?timeout=0", "/snapshot/" + tableId, "/create-table"}) {
            HttpURLConnection missing = ObserverHttpTestSupport.openConnection(server.getPort(), path, 2000);
            assertEquals(path, 403, missing.getResponseCode());
            HttpURLConnection wrong = ObserverHttpTestSupport.openGet(server.getPort(), path);
            wrong.setRequestProperty("Authorization", "Bearer wrong");
            assertEquals(path, 403, wrong.getResponseCode());
        }
        HttpURLConnection snapshot = ObserverHttpTestSupport.openGet(server.getPort(), "/snapshot/" + tableId);
        assertEquals(200, snapshot.getResponseCode());
        assertEquals("{\"released\":true}", readBody(snapshot));
    }

    @Test
    public void commandsBecomeReadyAfterConnection() throws Exception {
        for (String suffix : new String[]{"", "?timeout=-1", "?timeout=2147483648"}) {
            assertEquals(400, ObserverHttpTestSupport.openGet(server.getPort(), "/wait-for-commands" + suffix).getResponseCode());
        }
        assertEquals(408, ObserverHttpTestSupport.openGet(server.getPort(), "/wait-for-commands?timeout=0").getResponseCode());
        server.signalReady(this);
        command("create-table", 400, -1);
        assertEquals(200, ObserverHttpTestSupport.openGet(server.getPort(), "/wait-for-commands?timeout=1").getResponseCode());
    }

    @Test
    public void failedViewFailsTheCurrentWaitAndReleaseStillRuns() throws Exception {
        server.signalReady(this);
        command("create-table", 200);
        command("start-match", 200);
        command("watch", 200);
        game.fail(new IllegalStateException("cannot write game log"));
        assertTrue(command("wait-for-game-end", 502).contains("cannot write game log"));
        command("finish-game", 200);
        assertEquals(1, releases);
    }

    @Test
    public void lateCallbacksCannotSatisfyWatchOrEndForAnotherTable() throws Exception {
        server.signalReady(this);
        command("create-table", 200);
        command("start-match", 200);
        command("watch", 200);
        ObserverGame previous = game;
        previous.ended.complete(null);
        command("wait-for-game-end", 200);
        command("finish-game", 200);

        tableId = UUID.randomUUID();
        gameId = UUID.randomUUID();
        signalWatch = false;
        command("create-table", 200);
        command("start-match", 200);
        assertFalse(server.currentGame().acceptsWatch(previous.tableId, previous.gameId));
        assertFalse(server.currentGame().acceptsWatch(tableId, previous.gameId));
        assertTrue(command("watch", 408, 0).contains("timeout"));
        previous.watching.completeExceptionally(new IllegalStateException("late failure"));
        previous.ended.complete(null);
        assertFalse(game.watching.isDone());
        game.watching.complete(null);
        assertTrue(command("wait-for-game-end", 408, 0).contains("timeout"));
        game.ended.complete(null);
        command("wait-for-game-end", 200);
        command("finish-game", 200);
        assertEquals(2, releases);
    }

    @Test
    public void cancelReleasesBlockedWatchAndAllowsNewTable() throws Exception {
        signalWatch = false;
        server.signalReady(this);
        command("create-table", 200);
        command("start-match", 200);
        try (var executor = Executors.newSingleThreadExecutor()) {
            var watch = executor.submit(() -> command("watch", 502));
            assertTrue(watchEntered.await(2, TimeUnit.SECONDS));
            command("finish-game", 200);
            assertTrue(watch.get(2, TimeUnit.SECONDS).contains("cancelled"));
        }
        assertTrue(game.ended.isCompletedExceptionally());
        tableId = UUID.randomUUID();
        command("create-table", 200);
        command("finish-game", 200);
        assertEquals(2, releases);
    }

    @Test
    public void overlappingAndStaleCommandsDoNotReplaceOrReleaseTheOwner() throws Exception {
        server.signalReady(this);
        command("create-table", 200);
        assertTrue(command("create-table", 500).contains("still owned"));
        UUID owner = tableId;
        tableId = UUID.randomUUID();
        assertTrue(command("finish-game", 500).contains("Not the current table"));
        assertEquals(0, releases);
        tableId = owner;
        command("finish-game", 200);
        assertEquals(1, releases);
    }

    @Test
    public void failedWatchReportsReason() throws Exception {
        failure = "gameWatchStart failed for game " + gameId;
        server.signalReady(this);
        command("create-table", 200);
        command("start-match", 200);
        assertTrue(command("watch", 502).contains(failure));
        command("finish-game", 200);
    }

    private String command(String path, int status) throws Exception {
        return command(path, status, 5);
    }

    private String command(String path, int status, int timeout) throws Exception {
        JsonObject request = new JsonObject();
        request.addProperty("gameDir", "/tmp/game");
        request.addProperty("timeout", timeout);
        request.addProperty("tableId", tableId.toString());
        request.addProperty("gameId", gameId.toString());
        HttpURLConnection conn = postJson(server.getPort(), "/" + path, request.toString(), 6000);
        String body = readBody(conn);
        assertEquals(body, status, conn.getResponseCode());
        return body;
    }
}
