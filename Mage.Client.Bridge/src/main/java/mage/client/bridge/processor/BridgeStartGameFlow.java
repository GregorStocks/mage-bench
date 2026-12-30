package mage.client.bridge.processor;

import java.util.Objects;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

/** One keepAlive handler owns exactly one table, even before START_GAME arrives. */
public final class BridgeStartGameFlow {
    private final UUID tableId;
    private final CompletableFuture<UUID> started = new CompletableFuture<>();

    public BridgeStartGameFlow(UUID tableId) {
        this.tableId = Objects.requireNonNull(tableId);
    }

    public boolean pending() {
        return !started.isDone();
    }

    public boolean expects(UUID candidate) {
        return tableId.equals(candidate) && pending();
    }

    public UUID awaitResult(UUID requestedTableId) {
        if (!tableId.equals(requestedTableId)) {
            throw new IllegalArgumentException("Joined " + tableId + ", not " + requestedTableId);
        }
        try {
            return started.get(60, TimeUnit.SECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("Interrupted waiting for table " + tableId, e);
        } catch (TimeoutException e) {
            throw new IllegalStateException("START_GAME not received within 60s for table " + tableId, e);
        } catch (ExecutionException e) {
            throw new IllegalStateException("Failed to start table " + tableId + ": " + e.getCause().getMessage(), e.getCause());
        }
    }

    public void complete(UUID gameId) {
        started.complete(gameId);
    }

    public void fail(Throwable error) {
        started.completeExceptionally(error);
    }

    public boolean cancel() {
        return started.completeExceptionally(new IllegalStateException("Table " + tableId + " cancelled"));
    }
}
