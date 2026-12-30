package mage.gameservice;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.Callable;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.Executors;
import java.util.function.Function;

/** A slot is one table owner plus a fixed set of warm, independent player processes. */
final class GamePool implements AutoCloseable {
    static final class Busy extends IllegalStateException {
        Busy(String message) {
            super(message);
        }
    }

    private final List<Slot> slots = new ArrayList<>();
    private final Map<UUID, LiveGame> games = new LinkedHashMap<>();
    private CompletableFuture<Void> shutdown;
    final int agentsPerTable;

    GamePool(Path root, Worker server, int capacity, int agentsPerTable) throws Exception {
        this.agentsPerTable = agentsPerTable;
        List<Worker> workers = new ArrayList<>();
        try {
            List<Callable<Worker>> startup = new ArrayList<>();
            for (int i = 0; i < capacity; i++) {
                String owner = "owner_" + i;
                startup.add(() -> Worker.observer(root, server.port, owner));
                for (int j = 0; j < agentsPerTable; j++) {
                    String login = "seat_" + i + "_" + j;
                    startup.add(() -> Worker.bridge(root, server.port, login));
                }
            }
            try (var executor = Executors.newVirtualThreadPerTaskExecutor()) {
                Exception failure = null;
                for (var future : executor.invokeAll(startup)) {
                    try {
                        workers.add(future.get());
                    } catch (Exception ex) {
                        failure = collect(failure, ex);
                    }
                }
                if (failure != null) {
                    throw failure;
                }
            }
            Files.delete(root.resolve("server").resolve(ServerProcess.CARD_BACKUP));
            for (int i = 0; i < workers.size(); i += agentsPerTable + 1) {
                Slot slot = new Slot(workers.get(i), List.copyOf(workers.subList(i + 1, i + 1 + agentsPerTable)));
                slots.add(slot);
                for (Worker worker : slot.workers()) {
                    worker.exit.thenAccept(slot::lost);
                }
                server.exit.thenAccept(slot::lost);
            }
        } catch (Exception failure) {
            try {
                closeWorkers(workers);
            } catch (Exception cleanup) {
                failure.addSuppressed(cleanup);
            }
            throw failure;
        }
    }

    synchronized LiveGame create(GameRequest request) throws IOException {
        if (shutdown != null) {
            throw new Busy("Service shutting down");
        }
        Slot slot = slots.stream().filter(s -> !s.retired && s.game == null).findFirst()
                .orElseThrow(() -> new Busy("No free table"));
        Files.createDirectory(request.directory());
        LiveGame game = new LiveGame(request, slot.owner, slot.clients);
        games.put(game.id, game);
        slot.game = game;
        Thread.ofVirtual().name("game-" + game.id).start(slot::run);
        return game;
    }

    synchronized LiveGame find(UUID id) {
        return games.get(id);
    }

    synchronized <T> List<T> active(Function<LiveGame, T> describe) {
        return slots.stream().filter(s -> s.game != null).map(s -> describe.apply(s.game)).toList();
    }

    private final class Slot {
        final Worker owner;
        final List<Worker> clients;
        LiveGame game;
        boolean retired;

        Slot(Worker owner, List<Worker> clients) {
            this.owner = owner;
            this.clients = clients;
        }

        List<Worker> workers() {
            var workers = new ArrayList<>(clients);
            workers.add(owner);
            return workers;
        }

        void lost(Process child) {
            synchronized (GamePool.this) {
                retired = true;
                if (game != null) {
                    game.fail(new IllegalStateException("Lost worker " + child.pid()));
                }
            }
        }

        void run() {
            LiveGame current = game;
            LiveGame.View terminal = current.run();
            if (!current.reusable()) {
                try {
                    closeWorkers(workers());
                } catch (Exception failure) {
                    terminal = terminal.failed(failure);
                }
            }
            synchronized (GamePool.this) {
                retired |= !current.reusable();
                game = null;
                current.publish(terminal);
            }
        }
    }

    private static Exception collect(Exception first, Exception next) {
        if (first == null) {
            return next;
        }
        first.addSuppressed(next);
        return first;
    }

    private static void closeWorkers(List<Worker> workers) throws Exception {
        Exception failure = null;
        try (var executor = Executors.newVirtualThreadPerTaskExecutor()) {
            List<Callable<Void>> stops = workers.stream().<Callable<Void>>map(w -> () -> {
                w.close();
                return null;
            }).toList();
            for (var future : executor.invokeAll(stops)) {
                try {
                    future.get();
                } catch (Exception ex) {
                    failure = collect(failure, ex);
                }
            }
        }
        if (failure != null) {
            throw failure;
        }
    }

    private synchronized CompletableFuture<Void> shutdown() {
        if (shutdown == null) {
            var pending = slots.stream().map(s -> s.game).filter(java.util.Objects::nonNull).toList();
            shutdown = new CompletableFuture<>();
            pending.forEach(LiveGame::cancel);
            Thread.ofVirtual().start(() -> {
                try {
                    pending.forEach(game -> game.done.join());
                    closeWorkers(slots.stream().flatMap(s -> s.workers().stream()).toList());
                    for (LiveGame game : pending) {
                        if (game.view().error() != null) {
                            throw new IllegalStateException("Failed to shut down " + game.id + ": " + game.view().error());
                        }
                    }
                    shutdown.complete(null);
                } catch (Exception failure) {
                    shutdown.completeExceptionally(failure);
                }
            });
        }
        return shutdown;
    }

    @Override
    public void close() throws Exception {
        shutdown().get();
    }
}
