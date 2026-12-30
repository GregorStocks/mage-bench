package mage.remote;

import com.sun.net.httpserver.HttpHandler;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.Objects;

/** Private loopback control channels for the Java game service's child processes. */
public final class WorkerControl {
    public static final String TOKEN_ENV = "XMAGE_WORKER_TOKEN";

    private final String token;

    public WorkerControl(String token) {
        this.token = Objects.requireNonNull(token, "Missing worker credential");
        if (token.isBlank()) {
            throw new IllegalStateException("Empty worker credential");
        }
    }

    public static WorkerControl fromEnvironment() {
        return new WorkerControl(System.getenv(TOKEN_ENV));
    }

    public HttpHandler authenticated(HttpHandler handler) {
        return exchange -> {
            if (("Bearer " + token).equals(exchange.getRequestHeaders().getFirst("Authorization"))) {
                handler.handle(exchange);
            } else {
                exchange.sendResponseHeaders(403, -1);
                exchange.close();
            }
        };
    }

    /** Publish only after binding. A parent can never read a partial port number. */
    public static void publishPort(Path target, int port) throws IOException {
        Path tmp = target.resolveSibling(target.getFileName() + ".tmp");
        Files.writeString(tmp, port + "\n");
        Files.move(tmp, target, StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
    }
}
