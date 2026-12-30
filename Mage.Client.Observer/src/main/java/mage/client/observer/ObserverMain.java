package mage.client.observer;

import mage.remote.WorkerControl;
import org.apache.log4j.Logger;

import java.io.IOException;
import java.nio.file.Path;

/** Headless table owner launched by the game service. */
public final class ObserverMain {
    private static final Logger LOGGER = Logger.getLogger(ObserverMain.class);

    private ObserverMain() {
    }

    /** Bind a worker-specific loopback port and publish it atomically once listening. */
    static ObserverHealthServer startConfiguredHealthServer(WorkerControl control) throws IOException {
        String file = System.getProperty("xmage.observer.healthPortFile");
        if (file == null || file.isBlank()) {
            throw new IllegalStateException("Observer requires xmage.observer.healthPortFile");
        }
        Path portFile = Path.of(file);
        ObserverHealthServer server = new ObserverHealthServer(control);
        server.start();
        try {
            WorkerControl.publishPort(portFile, server.getPort());
            return server;
        } catch (IOException e) {
            server.close();
            throw e;
        }
    }

    public static void main(String[] args) {
        long startNanos = System.nanoTime();
        Thread.setDefaultUncaughtExceptionHandler((t, e) -> LOGGER.fatal(null, e));
        try (ObserverHealthServer server = startConfiguredHealthServer(WorkerControl.fromEnvironment())) {
            HeadlessObserver.run(server, startNanos);
        } catch (Exception failure) {
            LOGGER.fatal("Headless observer failed", failure);
            System.exit(1);
        }
        System.exit(0);
    }
}
