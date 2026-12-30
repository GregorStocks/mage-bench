package mage.client.observer;

import java.nio.file.Path;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;

/**
 * The observer panel retains its own table's signals and log directory.
 * A delayed callback can never signal or write to a subsequent game.
 */
final class ObserverGame {
    final Path directory;
    final UUID tableId;
    final CompletableFuture<Void> watching = new CompletableFuture<>();
    final CompletableFuture<Void> ended = new CompletableFuture<>();
    boolean started;
    volatile UUID gameId;

    ObserverGame(Path directory, UUID tableId) {
        this.directory = directory;
        this.tableId = tableId;
    }

    boolean owns(UUID tableId, UUID gameId) {
        return this.tableId.equals(tableId) && gameId.equals(this.gameId);
    }

    void fail(Throwable failure) {
        watching.completeExceptionally(failure);
        ended.completeExceptionally(failure);
    }

    void cancel() {
        fail(new IllegalStateException("Table " + tableId + " cancelled"));
    }
}
