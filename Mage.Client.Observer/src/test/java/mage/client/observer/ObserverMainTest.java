package mage.client.observer;

import mage.remote.WorkerControl;
import org.junit.After;
import org.junit.Before;
import org.junit.Rule;
import org.junit.Test;
import org.junit.rules.TemporaryFolder;

import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.file.Files;
import java.nio.file.Path;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotEquals;
import static org.junit.Assert.assertThrows;

public class ObserverMainTest {
    private static final String PORT_FILE = "xmage.observer.healthPortFile";
    private static final WorkerControl CONTROL = new WorkerControl(ObserverHttpTestSupport.TOKEN);
    private String originalPortFile;

    @Rule
    public TemporaryFolder folder = new TemporaryFolder();

    @Before
    public void setUp() {
        originalPortFile = System.clearProperty(PORT_FILE);
    }

    @After
    public void tearDown() {
        if (originalPortFile == null) {
            System.clearProperty(PORT_FILE);
        } else {
            System.setProperty(PORT_FILE, originalPortFile);
        }
    }

    @Test
    public void workerRequiresAPortFile() {
        assertThrows(IllegalStateException.class, () -> ObserverMain.startConfiguredHealthServer(CONTROL));
    }

    @Test
    public void concurrentWorkersPublishDistinctListeningPorts() throws Exception {
        Path first = folder.getRoot().toPath().resolve("gw0");
        Path second = folder.getRoot().toPath().resolve("gw1");
        try (ObserverHealthServer a = start(first); ObserverHealthServer b = start(second)) {
            assertNotEquals(a.getPort(), b.getPort());
            assertListening(first, a.getPort());
            assertListening(second, b.getPort());
        }
    }

    private static ObserverHealthServer start(Path portFile) throws Exception {
        System.setProperty(PORT_FILE, portFile.toString());
        return ObserverMain.startConfiguredHealthServer(CONTROL);
    }

    private static void assertListening(Path file, int port) throws Exception {
        assertEquals(port, Integer.parseInt(Files.readString(file).trim()));
        try (Socket socket = new Socket()) {
            socket.connect(new InetSocketAddress("127.0.0.1", port), 1000);
        }
    }
}
