package mage.gameservice;

import mage.remote.WorkerControl;
import mage.server.Main;

import java.io.IOException;
import java.math.BigInteger;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.nio.file.Path;

/** The service owns this JVM. Closing the parent's pipe also stops an orphaned server. */
public final class ServerProcess {
    private ServerProcess() {
    }

    public static void main(String[] args) {
        try {
            int port = availablePort();
            Main.start(new String[0], config -> {
                var server = config.getServer();
                server.setServerAddress("127.0.0.1");
                server.setPort(BigInteger.valueOf(port));
                server.setSecondaryBindPort(BigInteger.valueOf(-1));
            });
            WorkerControl.publishPort(Path.of(args[0]), port);
            if (System.in.read() != -1) {
                throw new IOException("Unexpected data on the XMage lifetime pipe");
            }
            System.exit(0);
        } catch (Exception failure) {
            failure.printStackTrace();
            System.exit(1);
        }
    }

    private static int availablePort() throws IOException {
        try (ServerSocket socket = new ServerSocket()) {
            socket.bind(new InetSocketAddress("127.0.0.1", 0));
            return socket.getLocalPort();
        }
    }
}
