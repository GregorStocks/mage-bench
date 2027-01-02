package mage.client.util;

import com.google.gson.Gson;
import com.google.gson.annotations.SerializedName;
import mage.constants.MultiplayerAttackOption;
import mage.constants.RangeOfInfluence;
import mage.constants.SkillLevel;
import mage.game.match.MatchOptions;
import mage.players.PlayerType;
import org.apache.log4j.Logger;

import java.io.File;
import java.io.FileReader;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * Configuration for AI puppeteer games, allowing specification of player types.
 *
 * Player types:
 * - "cpu" or "bot": Computer player (requires an explicit ai field)
 * - "sleepwalker": Headless client with MCP control (creates HUMAN slot)
 * - "pilot": LLM-powered strategic game player with MCP control (creates HUMAN slot)
 * - "replay": Headless client with scripted MCP tool calls for golden tests (creates HUMAN slot)
 * - "bridge": Headless client (creates HUMAN slot)
 *
 * Example config file (.context/ai-puppeteer-config.json):
 * {
 *   "players": [
 *     {"type": "sleepwalker", "name": "Sleepy"},
 *     {"type": "cpu", "name": "Mad AI 1", "ai": "COMPUTER_MAD"},
 *     {"type": "cpu", "name": "Monte Carlo", "ai": "COMPUTER_MONTE_CARLO"}
 *   ]
 * }
 */
public class AiPuppeteerConfig {

    private static final Logger LOGGER = Logger.getLogger(AiPuppeteerConfig.class);
    private static final String[] CONFIG_PATHS = {
        ".context/ai-puppeteer-config.json",           // If running from workspace root
        "../.context/ai-puppeteer-config.json",        // If running from Mage.Client/
        "Mage.Client/.context/ai-puppeteer-config.json" // Legacy path
    };

    private List<PlayerConfig> players = new ArrayList<>();
    private String gameType;   // e.g. "Two Player Duel", "Commander Free For All"
    private String deckType;   // e.g. "Constructed - Legacy", "Variant Magic - Freeform Commander"

    private String startingPlayer; // Optional fixed first turn for headless exhibitions

    public String getStartingPlayer() {
        return startingPlayer;
    }

    public List<PlayerConfig> getPlayers() {
        return players;
    }

    public void setPlayers(List<PlayerConfig> players) {
        this.players = players;
    }

    public String getGameType() {
        return gameType;
    }

    public String getDeckType() {
        return deckType;
    }

    /** Shared rules for the XMage desktop client and the headless table owner. */
    public MatchOptions createMatchOptions(String gameType, String deckType, String serverAddress) {
        MatchOptions options = new MatchOptions("AI Puppeteer", gameType, players.size() > 2);
        for (PlayerConfig player : players) {
            options.getPlayerTypes().add(player.getPlayerType());
        }
        options.setDeckType(deckType);
        options.setAttackOption(MultiplayerAttackOption.MULTIPLE);
        options.setRange(RangeOfInfluence.ALL);
        options.setFreeMulligans(gameType.toLowerCase(Locale.ROOT).contains("commander") ? 1 : 0);
        options.setSkillLevel(SkillLevel.CASUAL);
        options.setRollbackTurnsAllowed(true);
        options.setQuitRatio(100);
        options.setMinimumRating(0);
        options.setSpectatorsAllowed(true);
        options.setBannedUsers(IgnoreList.getIgnoredUsers(serverAddress));
        // Bots can finish before the owner receives the start response.
        options.setWatchBeforeStart(getBotCount() == players.size());
        return options;
    }

    public int getBotCount() {
        return (int) players.stream().filter(p -> p.isBot()).count();
    }

    public int getBridgeCount() {
        return (int) players.stream().filter(p -> p.isHeadless()).count();
    }

    public List<PlayerConfig> getBots() {
        List<PlayerConfig> bots = new ArrayList<>();
        for (PlayerConfig p : players) {
            if (p.isBot()) {
                bots.add(p);
            }
        }
        return bots;
    }

    public List<PlayerConfig> getBridges() {
        List<PlayerConfig> bridges = new ArrayList<>();
        for (PlayerConfig p : players) {
            if (p.isHeadless()) {
                bridges.add(p);
            }
        }
        return bridges;
    }

    public static class PlayerConfig {
        public String type; // "cpu"/"bot", "sleepwalker", "pilot", "replay", "bridge"
        public String ai;   // for bots: "COMPUTER_MAD", "COMPUTER_MONTE_CARLO"
        public String name;
        public String deck; // optional path to .dck file (relative to project root)
        public Integer maxInteractionsPerTurn; // per-game bridge loop limit
        public List<String> tools; // optional restriction on this player's MCP tools

        /**
         * Returns true if this is a CPU/bot player (server-controlled AI).
         */
        public boolean isBot() {
            return "bot".equals(type) || "cpu".equals(type);
        }

        /**
         * Returns true if this is a headless client player (needs HUMAN slot).
         */
        public boolean isHeadless() {
            return "bridge".equals(type) || "sleepwalker".equals(type) || "pilot".equals(type) || "replay".equals(type);
        }

        public PlayerType getPlayerType() {
            if (isHeadless()) {
                return PlayerType.HUMAN;
            }
            if (!isBot()) {
                throw new IllegalArgumentException("Unknown player type: \"" + type + "\". " +
                        "Valid types: cpu, bot, sleepwalker, pilot, replay, bridge");
            }
            if (PlayerType.COMPUTER_MAD.name().equals(ai)) {
                return PlayerType.COMPUTER_MAD;
            }
            if (PlayerType.COMPUTER_MONTE_CARLO.name().equals(ai)) {
                return PlayerType.COMPUTER_MONTE_CARLO;
            }
            throw new IllegalArgumentException("Invalid AI for " + name + ": " + ai
                    + ". Expected COMPUTER_MAD or COMPUTER_MONTE_CARLO");
        }
    }

    private static final String PLAYERS_CONFIG_ENV = "XMAGE_AI_PUPPETEER_PLAYERS_CONFIG";

    /**
     * Load config from environment variable, file, or return a default config with 4 bots.
     */
    public static AiPuppeteerConfig load() {
        // First, try to load from environment variable (passed by puppeteer)
        String configJson = System.getenv(PLAYERS_CONFIG_ENV);
        if (configJson != null && !configJson.isEmpty()) {
            try {
                Gson gson = new Gson();
                AiPuppeteerConfig config = gson.fromJson(configJson, AiPuppeteerConfig.class);
                if (config != null && config.players != null && !config.players.isEmpty()) {
                    // Debug: log each player's type
                    for (PlayerConfig p : config.players) {
                        LOGGER.info("  Player: " + p.name + ", type=" + p.type + ", isBot=" + p.isBot() + ", isHeadless=" + p.isHeadless());
                    }
                    LOGGER.info("Loaded AI puppeteer config from environment variable with " +
                            config.getBotCount() + " CPU players and " + config.getBridgeCount() + " headless players");
                    return config;
                }
            } catch (Exception e) {
                LOGGER.warn("Failed to parse AI puppeteer config from environment variable", e);
            }
        }

        // Fall back to file-based loading
        for (String path : CONFIG_PATHS) {
            File configFile = new File(path);
            if (configFile.exists()) {
                try (FileReader reader = new FileReader(configFile)) {
                    Gson gson = new Gson();
                    AiPuppeteerConfig config = gson.fromJson(reader, AiPuppeteerConfig.class);
                    if (config != null && config.players != null && !config.players.isEmpty()) {
                        LOGGER.info("Loaded AI puppeteer config from " + configFile.getAbsolutePath() +
                                " with " + config.getBotCount() + " CPU players and " + config.getBridgeCount() + " headless players");
                        return config;
                    }
                } catch (Exception e) {
                    LOGGER.warn("Failed to load AI puppeteer config from " + configFile.getAbsolutePath(), e);
                }
            }
        }

        // Default: 4 bots
        LOGGER.info("Using default AI puppeteer config (4 bots) - no config file found at any of: " + String.join(", ", CONFIG_PATHS));
        return createDefault();
    }

    private static AiPuppeteerConfig createDefault() {
        AiPuppeteerConfig config = new AiPuppeteerConfig();
        for (int i = 1; i <= 4; i++) {
            PlayerConfig player = new PlayerConfig();
            player.type = "bot";
            player.ai = "COMPUTER_MAD";
            player.name = "Computer " + i;
            config.players.add(player);
        }
        return config;
    }
}
