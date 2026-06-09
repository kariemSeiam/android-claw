import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.lang.instrument.Instrumentation;
import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.io.*;
import java.net.*;
import java.util.concurrent.atomic.AtomicReference;

/**
 * Claw Agent — Java agent that extracts 1P OAuth token from Android Studio.
 *
 * Loaded as -javaagent into Studio's JVM. Starts HTTP server on port 9999.
 * Extracts token on-demand via reflection into Studio's auth system.
 *
 * Endpoints:
 *   GET /token  — returns the OAuth access token (plain text)
 *   GET /health — returns {"status":"ok","token":"yes"|"no"}
 *   GET /force  — force fresh extraction attempt
 *   GET /debug  — detailed debug info about what was tried
 */
public class ClawAgent {

    private static final int PORT = 9999;
    private static volatile Instrumentation inst;
    private static final AtomicReference<String> cachedToken = new AtomicReference<>(null);

    // ── Agent entry points ──────────────────────────────────────────

    public static void premain(String args, Instrumentation instrumentation) {
        inst = instrumentation;
        startServer();
    }

    public static void agentmain(String args, Instrumentation instrumentation) {
        inst = instrumentation;
        startServer();
    }

    // ── HTTP Server ─────────────────────────────────────────────────

    private static void startServer() {
        try {
            HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", PORT), 0);

            server.createContext("/token", exchange -> {
                try {
                    String token = extractToken();
                    if (token != null) {
                        cachedToken.set(token);
                        byte[] body = token.getBytes("UTF-8");
                        exchange.getResponseHeaders().set("Content-Type", "text/plain");
                        exchange.sendResponseHeaders(200, body.length);
                        exchange.getResponseBody().write(body);
                    } else {
                        jsonResponse(exchange, 503, "{\"error\":\"no_token\"}");
                    }
                } catch (Exception e) {
                    try { jsonResponse(exchange, 500, "{\"error\":\"" + e.getMessage() + "\"}"); } catch (Exception ignored) {}
                } finally {
                    try { exchange.getResponseBody().close(); } catch (Exception ignored) {}
                }
            });

            server.createContext("/health", exchange -> {
                try {
                    String status = (cachedToken.get() != null || extractToken() != null) ? "yes" : "no";
                    jsonResponse(exchange, 200, "{\"status\":\"ok\",\"token\":\"" + status + "\"}");
                } catch (Exception ignored) {}
            });

            server.createContext("/force", exchange -> {
                try {
                    String token = extractToken();
                    if (token != null) {
                        cachedToken.set(token);
                        byte[] body = ("Refreshed: " + token.substring(0, Math.min(30, token.length())) + "...").getBytes("UTF-8");
                        exchange.getResponseHeaders().set("Content-Type", "text/plain");
                        exchange.sendResponseHeaders(200, body.length);
                        exchange.getResponseBody().write(body);
                    } else {
                        jsonResponse(exchange, 503, "{\"error\":\"no_token_found_after_scan\"}");
                    }
                } catch (Exception e) {
                    try { jsonResponse(exchange, 500, "{\"error\":\"" + e.getMessage() + "\"}"); } catch (Exception ignored) {}
                } finally {
                    try { exchange.getResponseBody().close(); } catch (Exception ignored) {}
                }
            });

            server.createContext("/debug", exchange -> {
                try {
                    String info = debugInfo();
                    byte[] body = info.getBytes("UTF-8");
                    exchange.getResponseHeaders().set("Content-Type", "text/plain");
                    exchange.sendResponseHeaders(200, body.length);
                    exchange.getResponseBody().write(body);
                } catch (Exception e) {
                    try { jsonResponse(exchange, 500, "{\"error\":\"" + e.getMessage() + "\"}"); } catch (Exception ignored) {}
                } finally {
                    try { exchange.getResponseBody().close(); } catch (Exception ignored) {}
                }
            });

            server.setExecutor(java.util.concurrent.Executors.newFixedThreadPool(4));
            server.start();
            System.out.println("[CLAW] Server on http://127.0.0.1:9999");
        } catch (Exception e) {
            System.err.println("[CLAW] Server failed: " + e);
        }
    }

    // ── Token Extraction ────────────────────────────────────────────

    private static String extractToken() {
        String token;

        // Method 1: Authenticator.Companion.current().getOauthToken()
        // The cleanest path — uses IntelliJ's extension point system
        token = tryAuthenticatorCompanion();
        if (token != null) return token;

        // Method 2: Direct Authenticator EP_NAME access
        // Skip the Companion, go straight to ExtensionPointName
        token = tryDirectExtensionPoint();
        if (token != null) return token;

        // Method 3: Scan for GoogleLoginAuthenticator instance via extension list
        token = tryScanAuthenticatorInstances();
        if (token != null) return token;

        // Method 4: Try getOauthToken directly on any loaded GoogleLoginAuthenticator class
        // by finding its instance through the extension system
        token = tryGetGoogleLoginAuthStatic();
        if (token != null) return token;

        return null;
    }

    /**
     * Method 1: Use Authenticator.Companion.current()
     * Companion is accessed via getDeclaredField("$$INSTANCE") + setAccessible
     */
    private static String tryAuthenticatorCompanion() {
        try {
            Class<?> companionClass = findClass("com.android.studio.ml.Authenticator$Companion");
            if (companionClass == null) return null;

            Object companionInstance = getKotlinCompanion(companionClass);
            if (companionInstance == null) return null;

            Method current = companionClass.getDeclaredMethod("current");
            Object authenticator = current.invoke(companionInstance);
            if (authenticator == null) return null;

            String token = invokeGetOauthToken(authenticator);
            if (token != null) {
                log("Token via Authenticator.Companion.current(): " + token.substring(0, Math.min(30, token.length())) + "...");
                return token;
            }
        } catch (Exception e) {
            log("tryAuthenticatorCompanion: " + e.getMessage());
        }
        return null;
    }

    /**
     * Method 2: Direct ExtensionPointName access
     * Create EP_NAME("com.android.sml.authenticator") and call getExtensionList()
     */
    private static String tryDirectExtensionPoint() {
        try {
            Class<?> epnClass = findClass("com.intellij.openapi.extensions.ExtensionPointName");
            if (epnClass == null) return null;

            // Create ExtensionPointName("com.android.sml.authenticator")
            Constructor<?> ctor = null;
            try {
                ctor = epnClass.getDeclaredConstructor(String.class);
            } catch (NoSuchMethodException e) {
                // Try the Companion.create() path
                Class<?> epnCompanion = findClass("com.intellij.openapi.extensions.ExtensionPointName$Companion");
                if (epnCompanion != null) {
                    Object comp = getKotlinCompanion(epnCompanion);
                    if (comp != null) {
                        Method create = epnCompanion.getDeclaredMethod("create", String.class);
                        Object epn = create.invoke(comp, "com.android.sml.authenticator");
                        return getTokenFromEPN(epn);
                    }
                }
                return null;
            }

            Object epn = ctor.newInstance("com.android.sml.authenticator");
            return getTokenFromEPN(epn);
        } catch (Exception e) {
            log("tryDirectExtensionPoint: " + e.getMessage());
        }
        return null;
    }

    private static String getTokenFromEPN(Object epn) {
        try {
            Method getExtList = epn.getClass().getMethod("getExtensionList");
            Object list = getExtList.invoke(epn);
            if (list == null) return null;

            // Try first element
            Method get = list.getClass().getMethod("get", int.class);
            Object authenticator = get.invoke(list, 0);
            if (authenticator == null) return null;

            String token = invokeGetOauthToken(authenticator);
            if (token != null) {
                log("Token via direct EP: " + token.substring(0, Math.min(30, token.length())) + "...");
                return token;
            }
        } catch (Exception e) {
            log("getTokenFromEPN: " + e.getMessage());
        }
        return null;
    }

    /**
     * Method 3: Scan all loaded classes for any Authenticator implementation
     * and try to find a singleton/instance
     */
    private static String tryScanAuthenticatorInstances() {
        try {
            if (inst == null) return null;

            for (Class<?> clazz : inst.getAllLoadedClasses()) {
                if (clazz.getName().equals("com.android.studio.ml.GoogleLoginAuthenticator")) {
                    log("Found GoogleLoginAuthenticator class loaded");

                    // Try to find INSTANCE field or companion
                    // GoogleLoginAuthenticator doesn't have a companion — it's created by IntelliJ's extension system
                    // But we can try to find it through the extension point

                    // Try: find the registered extension directly
                    // In IntelliJ, extensions register via plugin.xml and are instantiated lazily
                    // The extension point "com.android.sml.authenticator" holds the instance

                    // Alternative: scan for static fields that hold the instance
                    for (Field f : clazz.getDeclaredFields()) {
                        f.setAccessible(true);
                        if (java.lang.reflect.Modifier.isStatic(f.getModifiers()) &&
                            f.getType().getName().contains("GoogleLoginAuthenticator")) {
                            try {
                                Object instance = f.get(null);
                                if (instance != null) {
                                    log("Found static GoogleLoginAuthenticator instance: " + f.getName());
                                    String token = invokeGetOauthToken(instance);
                                    if (token != null) return token;
                                }
                            } catch (Exception ignored) {}
                        }
                    }
                    break;
                }
            }
        } catch (Exception e) {
            log("tryScanAuthenticatorInstances: " + e.getMessage());
        }
        return null;
    }

    /**
     * Method 4: Try the GoogleLoginAuthenticator via getOauthToken
     * by using IntelliJ's ApplicationManager to get the service
     */
    private static String tryGetGoogleLoginAuthStatic() {
        try {
            // GoogleLoginAuthenticator is registered as extension, not service
            // But maybe we can access it through AuthState or some other static ref
            Class<?> authStateClass = findClass("com.android.studio.ml.Authenticator$AuthState$Authorized");
            if (authStateClass != null) {
                log("Found Authorized state class — auth system is loaded");
            }

            // Try AiPluginLoginService path
            Class<?> loginServiceCompanion = findClass("com.google.tools.intellij.aiplugin.oauth.AiPluginLoginService$Companion");
            if (loginServiceCompanion != null) {
                Object companion = getKotlinCompanion(loginServiceCompanion);
                if (companion != null) {
                    Method getInstance = loginServiceCompanion.getDeclaredMethod("getInstance");
                    Object service = getInstance.invoke(companion);
                    if (service != null) {
                        log("Found AiPluginLoginService instance");
                        // Try various methods
                        for (Method m : service.getClass().getMethods()) {
                            String name = m.getName().toLowerCase();
                            if (name.contains("token") || name.contains("credential") || name.contains("oauth")) {
                                log("  method: " + m.getName() + " -> " + m.getReturnType().getName());
                            }
                        }
                        try {
                            Method getCreds = service.getClass().getMethod("getLoginCredentials");
                            Object creds = getCreds.invoke(service);
                            if (creds != null) {
                                Method getAccessToken = creds.getClass().getMethod("getAccessToken");
                                String token = (String) getAccessToken.invoke(creds);
                                if (token != null && !token.isEmpty()) {
                                    log("Token via AiPluginLoginService");
                                    return token;
                                }
                            }
                        } catch (Exception e) {
                            log("getLoginCredentials failed: " + e.getMessage());
                        }
                    }
                }
            }
        } catch (Exception e) {
            log("tryGetGoogleLoginAuthStatic: " + e.getMessage());
        }
        return null;
    }

    // ── Reflection helpers ──────────────────────────────────────────

    private static Object getKotlinCompanion(Class<?> companionClass) {
        try {
            // Try $$INSTANCE (Kotlin compiler generates this as package-private)
            Field f = companionClass.getDeclaredField("$$INSTANCE");
            f.setAccessible(true);
            return f.get(null);
        } catch (NoSuchFieldException e) {
            // Try INSTANCE (some Kotlin versions)
            try {
                Field f = companionClass.getDeclaredField("INSTANCE");
                f.setAccessible(true);
                return f.get(null);
            } catch (Exception e2) {
                log("No companion field found in " + companionClass.getName());
                return null;
            }
        } catch (Exception e) {
            log("getKotlinCompanion error: " + e.getMessage());
            return null;
        }
    }

    private static String invokeGetOauthToken(Object authenticator) {
        try {
            // Try getOauthToken() first (public method on Authenticator interface)
            Method getOauthToken = authenticator.getClass().getMethod("getOauthToken");
            String token = (String) getOauthToken.invoke(authenticator);
            if (token != null && !token.isEmpty()) return token;
        } catch (Exception e) {
            log("getOauthToken failed on " + authenticator.getClass().getName() + ": " + e.getMessage());
        }

        // Try getGeminiOAuthToken (might have the actual value)
        try {
            Method getGemini = authenticator.getClass().getDeclaredMethod("getGeminiOAuthToken");
            getGemini.setAccessible(true);
            String token = (String) getGemini.invoke(authenticator);
            if (token != null && !token.isEmpty()) return token;
        } catch (Exception ignored) {}

        return null;
    }

    private static Class<?> findClass(String name) {
        if (inst == null) return null;
        for (Class<?> clazz : inst.getAllLoadedClasses()) {
            if (clazz.getName().equals(name)) return clazz;
        }
        return null;
    }

    // ── Debug ───────────────────────────────────────────────────────

    private static String debugInfo() {
        StringBuilder sb = new StringBuilder();
        sb.append("=== CLAW Debug ===\n\n");

        // Check what classes are loaded
        String[] targets = {
            "com.android.studio.ml.Authenticator",
            "com.android.studio.ml.Authenticator$Companion",
            "com.android.studio.ml.GoogleLoginAuthenticator",
            "com.android.studio.ml.AiCodeLoginFeature",
            "com.android.studio.ml.GeminiLoginFeature",
            "com.google.tools.intellij.aiplugin.oauth.AiPluginLoginService",
            "com.google.tools.intellij.aiplugin.oauth.AiPluginLoginService$Companion",
            "com.intellij.openapi.extensions.ExtensionPointName",
            "com.intellij.openapi.application.ApplicationManager",
        };

        sb.append("Loaded classes:\n");
        for (String name : targets) {
            Class<?> c = findClass(name);
            sb.append("  ").append(c != null ? "YES" : " NO").append("  ").append(name).append("\n");
        }

        // Try to get companion and show fields
        sb.append("\nAuthenticator.Companion fields:\n");
        Class<?> companion = findClass("com.android.studio.ml.Authenticator$Companion");
        if (companion != null) {
            for (Field f : companion.getDeclaredFields()) {
                sb.append("  ").append(f.getName()).append(" : ").append(f.getType().getName());
                sb.append(" (").append(java.lang.reflect.Modifier.toString(f.getModifiers())).append(")\n");
            }
        }

        // Check extension point
        sb.append("\nExtension point attempt:\n");
        try {
            Class<?> epnClass = findClass("com.intellij.openapi.extensions.ExtensionPointName");
            if (epnClass != null) {
                java.lang.reflect.Constructor<?> ctor = epnClass.getDeclaredConstructor(String.class);
                Object epn = ctor.newInstance("com.android.sml.authenticator");
                Method getExtList = epn.getClass().getMethod("getExtensionList");
                Object list = getExtList.invoke(epn);
                if (list instanceof java.util.List) {
                    java.util.List<?> extList = (java.util.List<?>) list;
                    sb.append("  Extensions found: ").append(extList.size()).append("\n");
                    for (Object ext : extList) {
                        sb.append("    ").append(ext.getClass().getName()).append("\n");
                    }
                }
            }
        } catch (Exception e) {
            sb.append("  Error: ").append(e.getMessage()).append("\n");
        }

        // Try companion access
        sb.append("\nCompanion instance access:\n");
        if (companion != null) {
            try {
                Object comp = getKotlinCompanion(companion);
                sb.append("  Companion instance: ").append(comp != null ? "FOUND" : "null").append("\n");
                if (comp != null) {
                    Method current = companion.getDeclaredMethod("current");
                    try {
                        Object auth = current.invoke(comp);
                        sb.append("  current(): ").append(auth != null ? auth.getClass().getName() : "null").append("\n");
                        if (auth != null) {
                            // Show methods
                            for (Method m : auth.getClass().getMethods()) {
                                if (m.getName().contains("oauth") || m.getName().contains("OAuth") ||
                                    m.getName().contains("token") || m.getName().contains("Token")) {
                                    sb.append("    method: ").append(m.getName()).append("() -> ").append(m.getReturnType().getName()).append("\n");
                                }
                            }
                        }
                    } catch (Exception e) {
                        sb.append("  current() error: ").append(e.getMessage()).append("\n");
                    }
                }
            } catch (Exception e) {
                sb.append("  Error: ").append(e.getMessage()).append("\n");
            }
        }

        return sb.toString();
    }

    // ── Helpers ──────────────────────────────────────────────────────

    private static void log(String msg) {
        System.out.println("[CLAW] " + msg);
    }

    private static void jsonResponse(HttpExchange exchange, int code, String body) throws Exception {
        byte[] bytes = body.getBytes("UTF-8");
        exchange.getResponseHeaders().set("Content-Type", "application/json");
        exchange.sendResponseHeaders(code, bytes.length);
        exchange.getResponseBody().write(bytes);
    }
}
