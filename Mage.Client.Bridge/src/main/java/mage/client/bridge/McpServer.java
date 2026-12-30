package mage.client.bridge;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import org.apache.log4j.Logger;

import mage.client.bridge.tools.*;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Function;

/**
 * MCP (Model Context Protocol) server using HTTP transport.
 * Implements JSON-RPC 2.0 over HTTP POST on /mcp.
 */
public class McpServer {

    private static final Logger logger = Logger.getLogger(McpServer.class);
    private static final String PROTOCOL_VERSION = "2024-11-05";
    private static final String SERVER_NAME = "xmage-bridge";
    private static final String RESET_REFERENCES = "reset_card_references";
    private static final String SERVER_VERSION = "1.0.0";

    private static final Class<?>[] TOOL_CLASSES = {
        GetGameLogTool.class,
        GetGameHistoryTool.class,
        SendChatMessageTool.class,
        PassPriorityTool.class,
        GetGameStateTool.class,
        GetOracleTextTool.class,
        GetActionChoicesTool.class,
        ChooseActionTool.class,
        ConcedeTool.class,
    };

    private static final McpToolRegistry PLAYER_TOOLS = new McpToolRegistry(TOOL_CLASSES);

    /** Additional tools only available in keepAlive (multi-game) mode. */
    private static final Class<?>[] KEEP_ALIVE_TOOL_CLASSES = {
        JoinTableTool.class,
        AwaitGameStartTool.class,
    };

    private final BridgeMageClient client;
    private final Gson gson;
    private final AtomicBoolean running = new AtomicBoolean(false);
    private final McpToolRegistry registry;
    private HttpServer httpServer;
    private volatile boolean initialized;

    public static boolean validPlayerTools(List<String> names) {
        return PLAYER_TOOLS.supports(names);
    }

    public McpServer(BridgeMageClient client) {
        this(client, PLAYER_TOOLS);
    }

    McpServer(BridgeMageClient client, List<String> allowed) {
        this(client, PLAYER_TOOLS.restrictedTo(allowed));
    }

    private McpServer(BridgeMageClient client, McpToolRegistry registry) {
        this.client = client;
        this.gson = new GsonBuilder().create();
        this.registry = registry;
    }

    public McpServer(BridgeMageClient client, boolean keepAlive) {
        this(client, keepAlive ? keepAliveTools() : PLAYER_TOOLS);
    }

    private static McpToolRegistry keepAliveTools() {
        Class<?>[] allTools = new Class<?>[TOOL_CLASSES.length + KEEP_ALIVE_TOOL_CLASSES.length];
        System.arraycopy(TOOL_CLASSES, 0, allTools, 0, TOOL_CLASSES.length);
        System.arraycopy(KEEP_ALIVE_TOOL_CLASSES, 0, allTools, TOOL_CLASSES.length, KEEP_ALIVE_TOOL_CLASSES.length);
        return new McpToolRegistry(allTools);
    }

    /**
     * Start the MCP HTTP server on the given port. Blocks until shutdown.
     */
    public void start(int port) {
        running.set(true);

        try {
            httpServer = HttpServer.create(new InetSocketAddress("127.0.0.1", port), 0);
            // Use a virtual-thread executor so blocking tool calls (e.g.
            // pass_priority spinning for callbacks) don't prevent concurrent
            // requests (e.g. concede) from being handled.  The default
            // single-thread executor caused golden test timeouts: a stuck
            // pass_priority blocked the only handler thread, making the
            // subsequent concede unreachable until the HTTP socket timed out.
            httpServer.setExecutor(Executors.newVirtualThreadPerTaskExecutor());
            httpServer.createContext("/mcp", exchange ->
                    handleHttpRequest(exchange, body -> dispatch(body, client.getCallbackHandler())));
            httpServer.start();
            logger.info("MCP HTTP server started on port " + port);

            // Block until stopped
            while (running.get()) {
                try {
                    Thread.sleep(1000);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    break;
                }
            }
        } catch (IOException e) {
            logger.error("Failed to start MCP HTTP server on port " + port, e);
        } finally {
            if (httpServer != null) {
                httpServer.stop(0);
            }
            logger.info("MCP HTTP server stopped");
        }
    }

    public void stop() {
        running.set(false);
        if (httpServer != null) {
            // Give in-flight HTTP handlers time to complete before closing
            // connections.  passPriority polls every 200ms for game_over, so
            // 5s is more than enough for a clean response.
            httpServer.stop(5);
        }
    }

    record Reply(int status, byte[] body) {
        Reply(int status) {
            this(status, new byte[0]);
        }
    }

    static void handleHttpRequest(HttpExchange exchange, Function<String, Reply> dispatch) throws IOException {
        try (exchange) {
            if (!"POST".equalsIgnoreCase(exchange.getRequestMethod())) {
                exchange.sendResponseHeaders(405, -1);
                return;
            }
            // A slow network peer must not keep a seat occupied while reading or writing.
            String body = new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8);
            Reply reply = dispatch.apply(body);
            if (reply.body.length == 0) {
                exchange.sendResponseHeaders(reply.status, -1);
                return;
            }
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            exchange.sendResponseHeaders(reply.status, reply.body.length);
            exchange.getResponseBody().write(reply.body);
        }
    }

    Reply dispatch(String body, BridgeCallbackHandler handler) {
        return dispatch(body, handler, null);
    }

    Reply dispatch(String body, BridgeCallbackHandler handler, McpCallLog log) {
        String method;
        JsonElement id;
        JsonObject params;
        try {
            JsonObject message = JsonParser.parseString(body).getAsJsonObject();
            method = message.has("method") ? message.get("method").getAsString() : null;
            id = message.has("id") ? message.get("id") : null;
            params = message.has("params") ? message.getAsJsonObject("params") : null;
        } catch (Exception e) {
            logger.error("Error handling MCP HTTP request", e);
            return new Reply(200, gson.toJson(Map.of(
                    "jsonrpc", "2.0",
                    "error", errorObject(-32700, "Parse error: " + exceptionMessage(e))
            )).getBytes(StandardCharsets.UTF_8));
        }

        // Handle notifications (no id) — return 202 Accepted
        if (id == null) {
            handleNotification(method);
            return new Reply(202);
        }

        // Handle requests (have id) — return JSON-RPC response
        Map<String, Object> response = new HashMap<>();
        response.put("jsonrpc", "2.0");
        response.put("id", id);

        var call = log != null && "tools/call".equals(method) ? log.begin(id, params) : null;
        try {
            Object result = handleRequest(method, params, handler);
            response.put("result", result);
        } catch (Exception e) {
            logger.warn("[" + client.getUsername() + "] MCP request failed (" + method + "): " + e.getMessage());
            response.put("error", errorObject(-32603, exceptionMessage(e)));
        }

        if (call != null) {
            log.complete(call, (ToolReply) response.get("result"), response.get("error"), handler::observedGameSeq);
        }
        return new Reply(200, gson.toJson(response).getBytes(StandardCharsets.UTF_8));
    }

    private static Map<String, Object> errorObject(int code, String message) {
        var error = new LinkedHashMap<String, Object>();
        error.put("code", code);
        error.put("message", message);
        return error;
    }

    private static String exceptionMessage(Exception e) {
        String message = e.getMessage();
        return message != null ? message : e.getClass().getSimpleName();
    }

    private void handleNotification(String method) {
        if ("notifications/initialized".equals(method)) {
            logger.info("MCP client sent initialized notification");
            // Client is ready, nothing to do
        } else {
            logger.debug("Unhandled notification: " + method);
        }
    }

    private Object handleRequest(String method, JsonObject params, BridgeCallbackHandler handler) {
        return switch (method) {
            case "initialize" -> handleInitialize();
            case "magebench/seatStatus" -> handler.seatStatus(initialized);
            case "tools/list" -> handleToolsList();
            case "tools/call" -> handleToolsCall(params, handler);
            default -> throw new RuntimeException("Unknown method: " + method);
        };
    }

    private Map<String, Object> handleInitialize() {
        initialized = true;
        logger.info("MCP initialized with protocol version " + PROTOCOL_VERSION);
        return Map.of(
                "protocolVersion", PROTOCOL_VERSION,
                "capabilities", Map.of("tools", Map.of()),
                "serverInfo", Map.of("name", SERVER_NAME, "version", SERVER_VERSION)
        );
    }

    private Map<String, Object> handleToolsList() {
        return Map.of("tools", registry.getDefinitions());
    }

    record ToolReply(List<Map<String, String>> content, Map<String, Object> structuredContent, boolean isError) {}

    private ToolReply handleToolsCall(JsonObject params, BridgeCallbackHandler handler) {
        String toolName = params.has("name") && !params.get("name").isJsonNull()
                ? params.get("name").getAsString() : null;
        if (toolName == null) {
            throw new RuntimeException("Missing required 'name' parameter");
        }
        JsonObject arguments = params.has("arguments") ? params.getAsJsonObject("arguments") : new JsonObject();

        // Conversation resets are client metadata. They are never part of a model's tool arguments.
        JsonObject meta = params.getAsJsonObject("_meta");
        JsonElement reset = meta == null ? null : meta.get(RESET_REFERENCES);
        if (reset != null && (!reset.isJsonPrimitive() || !reset.getAsJsonPrimitive().isBoolean())) {
            throw new IllegalArgumentException(RESET_REFERENCES + " must be a boolean");
        }

        Object result = registry.call(toolName, arguments, handler);
        Map<String, Object> toolResult = McpToolRegistry.resultToMap(result);
        // choose_action also returns an ActionResult when the next decision is already pending.
        String text = result instanceof ActionResult action && Boolean.TRUE.equals(action.action_pending)
                ? handler.renderDecision(action, reset != null && reset.getAsBoolean())
                : gson.toJson(toolResult);
        return new ToolReply(List.of(Map.of("type", "text", "text", text)), toolResult, false);
    }

    /**
     * Print MCP tool definitions as JSON to stdout.
     * Used by `make regen-mcp-tools` to generate mcp-tools.json5.
     */
    public static void main(String[] args) {
        McpToolRegistry reg = new McpToolRegistry(TOOL_CLASSES);
        Gson gson = new GsonBuilder().setPrettyPrinting().disableHtmlEscaping().create();
        System.out.println(gson.toJson(reg.getDefinitions()));
    }
}
