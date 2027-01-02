package mage.client.observer;

import com.google.gson.Gson;
import com.google.gson.JsonObject;
import mage.cards.decks.DeckCardLists;
import mage.cards.decks.importer.DeckImporter;
import mage.client.util.AiPuppeteerConfig;
import mage.constants.MatchBufferTime;
import mage.constants.MatchTimeLimit;
import mage.game.match.MatchOptions;
import mage.interfaces.WatchResult;
import mage.remote.Session;
import mage.view.TableView;
import org.apache.log4j.Logger;

import java.nio.file.Path;
import java.util.Arrays;
import java.util.UUID;

/** Table operations for the connected observer session. */
final class ObserverTables implements ObserverHealthServer.Tables {
    private static final Logger LOGGER = Logger.getLogger(ObserverTables.class);
    private final Session session;

    ObserverTables(Session session) {
        this.session = session;
    }

    @Override
    public ObserverGame createTable(JsonObject cmd) throws Exception {
        AiPuppeteerConfig config = new Gson().fromJson(cmd.get("playersConfig"), AiPuppeteerConfig.class);
        // Reject bad requests before creating a table or reserving any players.
        var type = session.getGameTypes().stream().filter(t -> t.getName().equals(config.getGameType()))
                .findFirst().orElseThrow(() -> new IllegalArgumentException("Unknown game type " + config.getGameType()));
        int players = config.getPlayers().size();
        if (players < type.getMinPlayers() || players > type.getMaxPlayers()) {
            throw new IllegalArgumentException("Invalid player count for " + type.getName() + ": " + players);
        }
        if (!Arrays.asList(session.getDeckTypes()).contains(config.getDeckType())) {
            throw new IllegalArgumentException("Unknown deck type " + config.getDeckType());
        }
        UUID roomId = session.getMainRoomId();
        String gameDir = cmd.get("gameDir").getAsString();
        String choosingPlayer = cmd.get("choosingPlayer").getAsString();
        MatchOptions options = config.createMatchOptions(config.getGameType(), config.getDeckType(), session.getServerHost());
        options.setWinsNeeded(cmd.get("winsNeeded").getAsInt());
        options.setMatchTimeLimit(MatchTimeLimit.valueOf(cmd.get("matchTimeLimit").getAsString()));
        options.setMatchBufferTime(MatchBufferTime.valueOf(cmd.get("matchBufferTime").getAsString()));
        int life = cmd.get("customStartLife").getAsInt();
        if (life > 0) {
            options.setCustomStartLifeEnabled(true);
            options.setCustomStartLife(life);
        }
        options.setSkipInitShuffling(cmd.get("skipInitShuffling").getAsBoolean());
        if (!choosingPlayer.isEmpty()) {
            options.setChoosingPlayerName(choosingPlayer);
        }
        String starter = config.getStartingPlayer();
        if (starter != null) {
            options.setStartingPlayerName(starter);
        }
        options.setGameLogDir(gameDir);

        TableView table = session.createTable(roomId, options);
        if (table == null) {
            throw new IllegalStateException("Failed to create table for " + gameDir);
        }
        UUID tableId = table.getTableId();
        LOGGER.info("Created table " + tableId + " in " + gameDir);
        try {
            // Headless seats bring their own decks when they join.
            for (AiPuppeteerConfig.PlayerConfig bot : config.getBots()) {
                DeckCardLists deck = DeckImporter.importDeckFromFile(bot.deck, false);
                if (!session.joinTable(roomId, tableId, bot.name, bot.getPlayerType(), 1, deck, "")) {
                    throw new IllegalStateException("Failed to join bot " + bot.name + " at " + tableId);
                }
            }
            return new ObserverGame(Path.of(gameDir), tableId, options.isWatchBeforeStart());
        } catch (Exception e) {
            try {
                removeTable(tableId);
            } catch (RuntimeException cleanup) {
                e.addSuppressed(cleanup);
            }
            throw e;
        }
    }

    @Override
    public void startMatch(UUID tableId) {
        if (!session.startMatch(session.getMainRoomId(), tableId)) {
            throw new IllegalStateException("Failed to start table " + tableId);
        }
    }

    @Override
    public void watchTable(UUID tableId) {
        WatchResult result = session.watchTable(session.getMainRoomId(), tableId);
        if (!result.isSuccess()) {
            throw new IllegalStateException("watchTable failed for table " + tableId + ": " + result.getFailReason());
        }
    }

    @Override
    public void finishTable(ObserverGame game) throws Exception {
        try {
            game.close(session);
        } finally {
            if (game.ended.isCompletedExceptionally()) {
                removeTable(game.tableId);
            }
        }
        LOGGER.info("Released table " + game.tableId + " in " + game.directory);
    }

    private void removeTable(UUID tableId) {
        if (!session.removeTable(session.getMainRoomId(), tableId)) {
            throw new IllegalStateException("Failed to remove cancelled table " + tableId);
        }
    }
}
