package mage.gameservice;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.concurrent.CompletableFuture;

/** Launch from the checkout root with Java 21. See doc/game-service.md. */
public final class GameServiceMain {
    private GameServiceMain() {
    }

    public static void main(String[] args) throws Exception {
        if (args.length != 3) {
            throw new IllegalArgumentException("Usage: java -jar mage-game-service.jar WORK_DIR TABLES AGENTS_PER_TABLE");
        }
        Path root = Path.of(args[0]).toAbsolutePath().normalize();
        int tables = Integer.parseInt(args[1]);
        int agents = Integer.parseInt(args[2]);
        if (tables < 1 || tables > 10 || agents < 0) {
            throw new IllegalArgumentException("Expected 1–10 tables and a nonnegative agent count");
        }
        Path config = Path.of("Mage.Server/config/config.xml").toRealPath();
        Files.createDirectory(root);
        var stop = new CompletableFuture<Void>();
        var closed = new CompletableFuture<Void>();
        Thread hook = new Thread(() -> {
            stop.complete(null);
            closed.join();
        }, "game-service-shutdown");
        Runtime.getRuntime().addShutdownHook(hook);
        try (Worker server = Worker.server(root, config);
             GamePool pool = new GamePool(root, server, tables, agents);
             ControlApi api = new ControlApi(pool)) {
            api.start(root);
            CompletableFuture.anyOf(stop, api.shutdown, server.exit).get();
            if (server.exit.isDone()) {
                throw new IllegalStateException("XMage server exited before shutdown");
            }
        } finally {
            closed.complete(null);
        }
    }
}
