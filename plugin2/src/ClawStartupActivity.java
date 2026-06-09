package com.venom.claw;

import com.intellij.openapi.project.Project;
import com.intellij.openapi.startup.StartupActivity;
import com.sun.net.httpserver.HttpServer;
import java.lang.reflect.Method;
import java.net.InetSocketAddress;
import java.util.concurrent.Executors;

public class ClawStartupActivity implements StartupActivity {
    private static final int PORT = 9999;
    private static volatile String cachedToken = null;

    @Override
    public void runActivity(Project project) {
        System.out.println("[CLAW] Starting token server...");
        new Thread(() -> {
            try {
                HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", PORT), 0);
                server.createContext("/token", exchange -> {
                    try {
                        String t = extractToken();
                        if (t == null) t = cachedToken;
                        if (t == null) { json(exchange, 503, "{\"error\":\"no_token\"}"); return; }
                        byte[] b = t.getBytes("UTF-8");
                        exchange.getResponseHeaders().set("Content-Type", "text/plain");
                        exchange.sendResponseHeaders(200, b.length);
                        exchange.getResponseBody().write(b);
                    } catch (Exception e) {
                        json(exchange, 500, "{\"error\":\"" + e.getMessage() + "\"}");
                    }
                    exchange.getResponseBody().close();
                });
                server.createContext("/health", exchange -> {
                    try {
                        json(exchange, 200, "{\"status\":\"ok\",\"token\":\"" + (cachedToken != null ? "yes" : "no") + "\"}");
                    } catch (Exception ignored) {}
                    exchange.getResponseBody().close();
                });
                server.setExecutor(Executors.newFixedThreadPool(4));
                server.start();
                System.out.println("[CLAW] Server on http://127.0.0.1:" + PORT);
                cachedToken = extractToken();
                if (cachedToken != null) System.out.println("[CLAW] Token cached");
            } catch (Exception e) {
                System.err.println("[CLAW] Failed: " + e);
            }
        }, "claw-init").start();
    }

    private static String extractToken() {
        try {
            Class<?> comp = Class.forName("com.google.tools.intellij.aiplugin.oauth.AiPluginLoginService$Companion");
            Method gi = comp.getMethod("getInstance");
            Object svc = gi.invoke(null);
            if (svc == null) return null;
            Object creds = svc.getClass().getMethod("getLoginCredentials").invoke(svc);
            if (creds == null) return null;
            String t = (String) creds.getClass().getMethod("getAccessToken").invoke(creds);
            if (t != null && !t.isEmpty()) return t;
        } catch (Exception e) { System.out.println("[CLAW] AiPluginLoginService: " + e.getMessage()); }

        try {
            Class<?> comp = Class.forName("com.android.studio.ml.Authenticator$Companion");
            Object auth = comp.getMethod("current").invoke(null);
            if (auth == null) return null;
            return (String) auth.getClass().getMethod("getOauthToken").invoke(auth);
        } catch (Exception e) { System.out.println("[CLAW] Authenticator: " + e.getMessage()); }

        return null;
    }

    private static void json(com.sun.net.httpserver.HttpExchange x, int code, String body) throws Exception {
        byte[] b = body.getBytes("UTF-8");
        x.getResponseHeaders().set("Content-Type", "application/json");
        x.sendResponseHeaders(code, b.length);
        x.getResponseBody().write(b);
    }
}
