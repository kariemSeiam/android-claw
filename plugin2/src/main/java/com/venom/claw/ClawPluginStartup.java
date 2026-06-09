package com.venom.claw;

import com.intellij.openapi.project.Project;
import com.intellij.openapi.startup.StartupActivity;

/**
 * Claw plugin entry point — starts the token extraction server when Studio loads.
 */
public class ClawPluginStartup implements StartupActivity {
    @Override
    public void runActivity(Project project) {
        ClawTokenServer server = new ClawTokenServer();
        server.start();
    }
}
