package mage.gameservice;

import com.google.gson.Gson;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import mage.client.bridge.BridgeClient;
import mage.client.observer.ObserverMain;
import mage.remote.WorkerControl;

import java.io.File;
import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.stream.Collectors;
import java.util.zip.ZipFile;

/** One supervised JVM. Its stdin is a lifetime pipe, never a player transport. */
final class Worker implements AutoCloseable, LiveGame.Channel {
    static final class Rejected extends IllegalStateException {
        Rejected(String message) { super(message); }
    }
    private static final Gson JSON = new Gson();
    private static final HttpClient HTTP = HttpClient.newBuilder().version(HttpClient.Version.HTTP_1_1).build();
    private final Process process;
    private final Path directory;
    private final String token;
    private boolean closed;
    final int port;
    final CompletableFuture<Process> exit;

    static Worker server(Path root, Path config) throws Exception {
        var flags = new ArrayList<>(List.of("-Xmx2g", "-Dxmage.config.path=" + config,
                "-Dxmage.server.classpathPlugins=true", "-Dxmage.testMode=true"));
        String sets = System.getProperty("xmage.sets.allowed");
        if (sets != null) {
            flags.add("-Dxmage.sets.allowed=" + sets);
        }
        return launch(root.resolve("server"), ServerProcess.class, flags, null);
    }

    static Worker observer(Path root, int serverPort, String login) throws Exception {
        Worker owner = launch(root.resolve(login), ObserverMain.class, List.of(
                "-Xmx512m", "-Dxmage.observer.keepAlive=true", "-Dxmage.observer.managed=true",
                "-Dxmage.aiPuppeteer.server=127.0.0.1", "-Dxmage.aiPuppeteer.port=" + serverPort,
                "-Dxmage.aiPuppeteer.user=" + login, "-Dxmage.aiPuppeteer.password="
        ), "xmage.observer.healthPortFile");
        try {
            owner.call("/wait-for-commands?timeout=60", null, 65).get();
            return owner;
        } catch (Exception failure) {
            try {
                owner.close();
            } catch (Exception cleanup) {
                failure.addSuppressed(cleanup);
            }
            throw failure;
        }
    }

    static Worker bridge(Path root, int serverPort, String login) throws Exception {
        return launch(root.resolve(login), BridgeClient.class, List.of(
                "-Xmx256m", "-Dxmage.bridge.keepAlive=true", "-Dxmage.bridge.server=127.0.0.1",
                "-Dxmage.bridge.port=" + serverPort, "-Dxmage.bridge.username=" + login
        ), "xmage.bridge.controlPortFile");
    }

    private Worker(Process process, Path directory, String token, int port) {
        this.process = process;
        this.directory = directory;
        this.token = token;
        this.port = port;
        this.exit = process.onExit();
    }

    // A client must have the server's card data before its first lookup, but
    // each JVM needs its own writable H2 files and locks.
    private static void copyCardDatabase(Path directory) throws IOException {
        Path backup = directory.resolveSibling("server").resolve(ServerProcess.CARD_BACKUP);
        try (var archive = new ZipFile(backup.toFile())) {
            var entry = archive.getEntry(ServerProcess.CARD_DATABASE);
            if (entry == null) {
                throw new IOException("Missing " + ServerProcess.CARD_DATABASE + " in " + backup);
            }
            Path db = Files.createDirectory(directory.resolve("db"));
            try (var input = archive.getInputStream(entry)) {
                Files.copy(input, db.resolve(ServerProcess.CARD_DATABASE));
            }
        }
    }

    private static Worker launch(Path directory, Class<?> main, List<String> flags, String portProperty)
            throws Exception {
        Files.createDirectory(directory);
        Path portFile = directory.resolve("port");
        Path log = directory.resolve("process.log");
        String classpath = Arrays.stream(System.getProperty("java.class.path").split(File.pathSeparator))
                .map(entry -> Path.of(entry).toAbsolutePath().toString()).collect(Collectors.joining(File.pathSeparator));
        // As in the golden suite, favor fast class loading for the card catalog
        // and send small loopback MCP responses without a delayed ACK.
        var args = new ArrayList<>(List.of(Path.of(System.getProperty("java.home"), "bin", "java").toString(),
                "-XX:TieredStopAtLevel=1", "-Dsun.net.httpserver.nodelay=true",
                "--add-opens=java.base/java.io=ALL-UNNAMED", "-Djava.awt.headless=true", "-cp", classpath));
        args.addAll(flags);
        if (portProperty != null) {
            copyCardDatabase(directory);
            args.add("-D" + portProperty + "=" + portFile);
        }
        args.add(main.getName());
        if (portProperty == null) {
            args.add(portFile.toString());
        }
        var builder = new ProcessBuilder(args).directory(directory.toFile())
                .redirectErrorStream(true).redirectOutput(log.toFile());
        builder.environment().remove("DISPLAY");
        builder.environment().remove("WAYLAND_DISPLAY");
        String token = UUID.randomUUID().toString();
        builder.environment().put(WorkerControl.TOKEN_ENV, token);
        Process child = builder.start();
        try {
            Files.writeString(directory.resolve("pid"), child.pid() + "\n");
            long deadline = System.nanoTime() + TimeUnit.MINUTES.toNanos(3);
            while (!Files.exists(portFile)) {
                if (child.waitFor(20, TimeUnit.MILLISECONDS)) {
                    throw new IOException(main.getSimpleName() + " exited " + child.exitValue() + " during startup, see " + log);
                }
                if (System.nanoTime() >= deadline) {
                    throw new TimeoutException("Worker never signalled readiness, see " + log);
                }
            }
            return new Worker(child, directory, token, Integer.parseInt(Files.readString(portFile).trim()));
        } catch (Exception failure) {
            child.destroyForcibly().waitFor();
            throw failure;
        }
    }

    @Override
    public CompletableFuture<JsonObject> call(String path, Object request, int timeoutSeconds) {
        var builder = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + path))
                .timeout(Duration.ofSeconds(timeoutSeconds))
                .header("Authorization", "Bearer " + token);
        if (request != null) {
            builder.header("Content-Type", "application/json").POST(HttpRequest.BodyPublishers.ofString(JSON.toJson(request)));
        }
        return HTTP.sendAsync(builder.build(), HttpResponse.BodyHandlers.ofString()).thenApply(response -> {
            if (response.statusCode() != 200) {
                throw new Rejected(path + " returned " + response.statusCode() + " " + response.body());
            }
            return JsonParser.parseString(response.body()).getAsJsonObject();
        });
    }

    @Override
    public void close() throws Exception {
        // Slot retirement reports the exit to its game. Pool shutdown runs
        // after all games finish and must not report that same exit again.
        if (closed) {
            return;
        }
        if (process.isAlive()) {
            try {
                process.getOutputStream().close();
            } finally {
                if (!process.waitFor(10, TimeUnit.SECONDS)) {
                    process.destroyForcibly().waitFor();
                    throw new TimeoutException("Worker " + process.pid() + " did not exit after closing stdin");
                }
            }
        }
        int status = process.exitValue();
        closed = true;
        Files.delete(directory.resolve("db").resolve(ServerProcess.CARD_DATABASE));
        if (status != 0) {
            throw new IOException("Worker " + process.pid() + " exited " + status);
        }
    }
}
