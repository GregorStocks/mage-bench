package mage.remote;

import org.junit.jupiter.api.Test;

import java.util.concurrent.CancellationException;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class RemotingTaskTest {
    private final SessionImpl session = new SessionImpl(null);

    @Test
    void preservesRemotingFailure() {
        Throwable failure = new Throwable("connection failed");
        SessionImpl.RemotingTask task = session.new RemotingTask() {
            @Override
            public boolean work() throws Throwable {
                throw failure;
            }
        };
        assertThatThrownBy(task::doWork).isSameAs(failure);
    }

    @Test
    void cancellationInterruptsTheRpc() throws InterruptedException {
        CountDownLatch interrupted = new CountDownLatch(1);
        SessionImpl.RemotingTask task = session.new RemotingTask() {
            @Override
            public boolean work() {
                cancel();
                if (Thread.currentThread().isInterrupted()) {
                    interrupted.countDown();
                }
                return true;
            }
        };
        assertThatThrownBy(task::doWork).isInstanceOf(CancellationException.class);
        assertThat(interrupted.await(2, TimeUnit.SECONDS)).isTrue();
    }
}
