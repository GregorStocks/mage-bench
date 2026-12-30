package mage.player.ai;

import mage.util.ThreadUtils;
import org.junit.jupiter.api.Test;

import java.time.Duration;
import java.util.List;
import java.util.concurrent.Callable;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class MonteCarloWorkerTest {
    @Test
    void interruptedSearchJoinsWorkersBeforeReleasingTheTree() throws Exception {
        var owner = new CompletableFuture<Thread>();
        var worker = new CompletableFuture<Thread>();
        var stopped = new CompletableFuture<Void>();
        var release = new CountDownLatch(1);
        Callable<Boolean> search = () -> {
            worker.complete(Thread.currentThread());
            try {
                release.await();
                return true;
            } finally {
                stopped.complete(null);
            }
        };
        try (var pool = Executors.newSingleThreadExecutor()) {
            var game = pool.submit(() -> {
                owner.complete(Thread.currentThread());
                ComputerPlayerMCTS.runSimulations(List.of(search), 60);
            });
            try {
                var thread = worker.get(10, TimeUnit.SECONDS);
                owner.get(10, TimeUnit.SECONDS).interrupt();
                assertThatThrownBy(() -> game.get(10, TimeUnit.SECONDS)).hasRootCauseInstanceOf(InterruptedException.class);
                assertThat(stopped).isCompleted();
                assertThat(thread.join(Duration.ofSeconds(5))).isTrue();
            } finally {
                release.countDown();
            }
        }
    }

    @Test
    void simulationErrorsReachTheGame() {
        var failure = new IllegalArgumentException("invalid search state");
        Callable<Boolean> search = () -> {
            ThreadUtils.ensureRunInGameThread();
            throw failure;
        };
        assertThatThrownBy(() -> ComputerPlayerMCTS.runSimulations(List.of(search), 10))
                .isInstanceOf(IllegalStateException.class).hasCause(failure);
    }
}
