package mage.gameservice;

import mage.cards.repository.DatabaseUtils;
import mage.remote.WorkerControl;
import mage.server.Main;

import java.io.IOException;
import java.math.BigInteger;
import java.nio.file.Path;
import java.sql.DriverManager;

/** The service owns this JVM. Closing the parent's pipe also stops an orphaned server. */
public final class ServerProcess {
    static final String CARD_BACKUP = "cards.zip";
    static final String CARD_DATABASE = DatabaseUtils.DB_NAME_CARDS + ".mv.db";

    private ServerProcess() {
    }

    public static void main(String[] args) {
        try {
            int port = Main.start(new String[0], config -> {
                var server = config.getServer();
                server.setServerAddress("127.0.0.1");
                server.setPort(BigInteger.ZERO);
                server.setSecondaryBindPort(BigInteger.valueOf(-1));
            });
            if (port <= 0) {
                throw new IllegalStateException("XMage did not bind a port");
            }
            // A first lookup against an empty client database loads every expansion
            // and its card classes. Snapshot the server's catalog once, while live.
            String catalog = DatabaseUtils.prepareH2Connection(DatabaseUtils.DB_NAME_CARDS, true);
            try (var db = DriverManager.getConnection(catalog + ";IFEXISTS=TRUE");
                 var statement = db.createStatement()) {
                statement.execute("BACKUP TO '" + CARD_BACKUP + "'");
            }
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
}
