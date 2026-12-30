package mage.client.observer;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import mage.view.ChatMessage.MessageType;
import org.junit.Test;

import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertThrows;
import static org.junit.Assert.assertTrue;

public class ObserverGameEventLoggerTest {
    @Test
    public void missingGameDirectoryFailsBeforeWatchIsSignalled() throws Exception {
        Path missing = Files.createTempDirectory("missing-game-");
        Files.delete(missing);
        ObserverGameEventLogger logger = new ObserverGameEventLogger();
        assertThrows(UncheckedIOException.class, () -> logger.init(missing));
    }

    @Test
    public void cancelledTableCannotReopenItsLogOnALateUpdate() throws Exception {
        Path directory = Files.createTempDirectory("cancelled-");
        Path log = directory.resolve("game_events.jsonl");
        try {
            ObserverGameEventLogger logger = new ObserverGameEventLogger();
            logger.init(directory);
            logger.logChat(MessageType.TALK, "before", "Pilot");
            logger.close();
            logger.init(directory);
            logger.logChat(MessageType.TALK, "after", "Pilot");
            assertEquals(1, Files.readAllLines(log).size());
        } finally {
            Files.deleteIfExists(log);
            Files.delete(directory);
        }
    }

    @Test
    public void logChatEventWritesStructuredJsonl() throws Exception {
        Path tempDir = Files.createTempDirectory("observer-events-");
        try {
            ObserverGameEventLogger logger = new ObserverGameEventLogger();
            logger.init(tempDir);

            logger.logChat(MessageType.TALK, "hello table", "Pilot One");
            logger.logGameOver("done");

            Path logFile = tempDir.resolve("game_events.jsonl");
            assertTrue(Files.exists(logFile));

            List<String> lines = Files.readAllLines(logFile, StandardCharsets.UTF_8);
            assertEquals(2, lines.size());

            JsonObject chatEvent = JsonParser.parseString(lines.get(0)).getAsJsonObject();
            assertEquals("player_chat", chatEvent.get("type").getAsString());
            assertEquals("Pilot One", chatEvent.get("from").getAsString());
            assertEquals("hello table", chatEvent.get("message").getAsString());
            assertEquals(1, chatEvent.get("seq").getAsInt());

            JsonObject gameOverEvent = JsonParser.parseString(lines.get(1)).getAsJsonObject();
            assertEquals("game_over", gameOverEvent.get("type").getAsString());
            assertEquals("done", gameOverEvent.get("message").getAsString());
            assertEquals(2, gameOverEvent.get("seq").getAsInt());
        } finally {
            Files.deleteIfExists(tempDir.resolve("game_events.jsonl"));
            Files.deleteIfExists(tempDir);
        }
    }
}
