package com.venom.claw;

import com.intellij.openapi.application.ApplicationManager;
import com.intellij.openapi.diagnostic.Logger;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import com.sun.net.httpserver.HttpServer;

import java.lang.reflect.Method;
import java.net.InetSocketAddress;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

/**
 * Claw Token Server — runs inside Android Studio's JVM.
 *
 * Extracts the 1P OAuth token from GeminiLoginFeature/GoogleLoginAuthenticator
 * via reflection. The token has the auth/aida and auth/aicode scopes needed
 * for AICode gRPC.
 *
 * Endpoints:
 *   GET /token  — returns the OAuth access token (plain text)
 *   GET /health — returns {"status":"ok","token":"yes"|"no"}
 */
public class ClawTokenServer {
    private static final Logger LOG = Logger.getInstance(ClawTokenServer.class);
    private static final int PORT = 9999;
    private static final int RETRY_INTERVAL_MS = 3000;
    private static final int MAX_RETRIES = 120; // 6 minutes

    private HttpServer server;
    private final AtomicReference<String> cachedToken = new AtomicReference<>(null);

    public void start() {
        try {
            server = HttpServer.create(new InetSocketAddress("127.0.0.1", PORT), 0);
            server.createContext("/token", this::handleToken);
            server.createContext("/health", this::handleHealth);
            server.setExecutor(Executors.newFixedThreadPool(4));
            server.start();
            LOG.info("[CLAW] Token server started on port " + PORT);

            // Start token extraction in background
            Thread extractionThread = new Thread(this::extractTokenLoop, "claw-token-extractor");
            extractionThread.setDaemon(true);
            extractionThread.start();

            // Start periodic refresh
            Thread refreshThread = new Thread(this::refreshLoop, "claw-token-refresher");
            refreshThread.setDaemon(true);
            refreshThread.start();

        } catch (Exception e) {
            LOG.error("[CLAW] Failed to start token server", e);
        }
    }

    public void stop() {
        if (server != null) {
            server.stop(0);
            server = null;
        }
    }

    private void extractTokenLoop() {
        LOG.info("[CLAW] Starting token extraction...");
        for (int i = 0; i < MAX_RETRIES; i++) {
            try {
                String token = extractToken();
                if (token != null && !token.isEmpty()) {
                    cachedToken.set(token);
                    LOG.info("[CLAW] Token extracted successfully (" + token.substring(0, Math.min(30, token.length())) + "...)");
                    return;
                }
            } catch (Exception e) {
                LOG.debug("[CLAW] Token extraction attempt " + (i + 1) + " failed: " + e.getMessage());
            }
            try {
                Thread.sleep(RETRY_INTERVAL_MS);
            } catch (InterruptedException e) {
                return;
            }
        }
        LOG.warn("[CLAW] Token extraction timed out after " + MAX_RETRIES + " retries");
    }

    private void refreshLoop() {
        // Wait for initial extraction
        try { Thread.sleep(30000); } catch (InterruptedException e) { return; }

        while (true) {
            try {
                String token = extractToken();
                if (token != null && !token.isEmpty()) {
                    String old = cachedToken.get();
                    if (!token.equals(old)) {
                        cachedToken.set(token);
                        LOG.info("[CLAW] Token refreshed");
                    }
                }
            } catch (Exception e) {
                LOG.debug("[CLAW] Token refresh failed: " + e.getMessage());
            }
            try {
                // Refresh every 5 minutes
                Thread.sleep(300000);
            } catch (InterruptedException e) {
                return;
            }
        }
    }

    /**
     * Extract the OAuth token using reflection.
     * Tries multiple paths into Studio's auth system.
     */
    private String extractToken() {
        // Method 1: GoogleLoginAuthenticator.Companion.current().getOauthToken()
        // This is the path used by TokenCallCredentials
        try {
            Class<?> authenticatorCompanion = Class.forName(
                "com.android.studio.ml.Authenticator$Companion");
            Method current = authenticatorCompanion.getMethod("current");
            Object authenticator = current.invoke(null);
            if (authenticator != null) {
                Method getOauthToken = authenticator.getClass().getMethod("getOauthToken");
                String token = (String) getOauthToken.invoke(authenticator);
                if (token != null && !token.isEmpty()) {
                    return token;
                }
            }
        } catch (ClassNotFoundException e) {
            // Authenticator not loaded yet
        } catch (Exception e) {
            LOG.debug("[CLAW] Authenticator path failed: " + e.getMessage());
        }

        // Method 2: GeminiLoginFeature.credential().getAccessToken()
        // This reads from the stored credential
        try {
            Class<?> aiCodeFeature = Class.forName(
                "com.android.studio.ml.AiCodeLoginFeature");
            Object feature = aiCodeFeature.getDeclaredConstructor().newInstance();
            Method credential = feature.getClass().getMethod("credential");
            Object cred = credential.invoke(feature);
            if (cred != null) {
                Method getAccessToken = cred.getClass().getMethod("getAccessToken");
                String token = (String) getAccessToken.invoke(cred);
                if (token != null && !token.isEmpty()) {
                    return token;
                }
            }
        } catch (ClassNotFoundException e) {
            // AiCodeLoginFeature not loaded yet
        } catch (Exception e) {
            LOG.debug("[CLAW] AiCodeLoginFeature path failed: " + e.getMessage());
        }

        // Method 3: AiPluginLoginService path (older Studio versions)
        try {
            Class<?> loginServiceCompanion = Class.forName(
                "com.google.tools.intellij.aiplugin.oauth.AiPluginLoginService$Companion");
            Method getInstance = loginServiceCompanion.getMethod("getInstance");
            Object instance = getInstance.invoke(null);
            if (instance != null) {
                Method getLoginCredentials = instance.getClass().getMethod("getLoginCredentials");
                Object creds = getLoginCredentials.invoke(instance);
                if (creds != null) {
                    Method getAccessToken = creds.getClass().getMethod("getAccessToken");
                    String token = (String) getAccessToken.invoke(creds);
                    if (token != null && !token.isEmpty()) {
                        return token;
                    }
                }
            }
        } catch (ClassNotFoundException e) {
            // AiPluginLoginService not available
        } catch (Exception e) {
            LOG.debug("[CLAW] AiPluginLoginService path failed: " + e.getMessage());
        }

        return null;
    }

    private void handleToken(HttpExchange exchange) {
        try {
            String token = cachedToken.get();
            if (token == null) {
                // Try fresh extraction
                token = extractToken();
                if (token != null) {
                    cachedToken.set(token);
                }
            }
            if (token == null || token.isEmpty()) {
                sendJson(exchange, 503, "{\"error\":\"no_token\"}");
            } else {
                byte[] body = token.getBytes("UTF-8");
                exchange.getResponseHeaders().set("Content-Type", "text/plain");
                exchange.sendResponseHeaders(200, body.length);
                exchange.getResponseBody().write(body);
            }
        } catch (Exception e) {
            try { sendJson(exchange, 500, "{\"error\":\"" + e.getMessage() + "\"}"); } catch (Exception ignored) {}
        } finally {
            try { exchange.getResponseBody().close(); } catch (Exception ignored) {}
        }
    }

    private void handleHealth(HttpExchange exchange) {
        try {
            String tokenStatus = cachedToken.get() != null ? "yes" : "no";
            sendJson(exchange, 200,
                "{\"status\":\"ok\",\"token\":\"" + tokenStatus + "\"}");
        } catch (Exception ignored) {}
    }

    private void sendJson(HttpExchange exchange, int code, String body) throws Exception {
        byte[] bytes = body.getBytes("UTF-8");
        exchange.getResponseHeaders().set("Content-Type", "application/json");
        exchange.sendResponseHeaders(code, bytes.length);
        exchange.getResponseBody().write(bytes);
    }
}
