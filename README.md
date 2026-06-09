# android-claw

**Claude Code's Android AI expert — backed by Google's own AICode gRPC service.**

Not a wrapper around a public API. A direct gRPC connection to `aicode.googleapis.com:443` — the same backend that powers Android Studio's Gemini. 21 tools. Live web grounding. Official Google Android migration skills. ADB device control. Full Gradle integration.

---

## What it gives Claude Code

| Category | Tool | What it does |
|----------|------|--------------|
| **AI** | `claw_ask` | Android questions via Gemini (REST or gRPC, auto-selected) |
| | `claw_ask_docs` | Same, but grounded in live Google Search — answers cite real docs |
| | `claw_ask_skill` | Guided by official Google Android migration playbooks |
| | `claw_complete` | In-file code completion via AIDA (Android-trained model) |
| **Skills** | `claw_list_skills` | List 14+ official Android migration playbooks |
| | `claw_get_skill` | Get the full playbook content |
| | `claw_search_skills` | Search playbooks by keyword |
| **Device** | `claw_devices` | List ADB-connected devices and emulators |
| | `claw_logcat` | Read recent logcat output (with tag filter) |
| | `claw_screenshot` | Capture device screen, returns path + base64 PNG |
| | `claw_shell` | Run `adb shell` commands |
| | `claw_ui_hierarchy` | Dump UI hierarchy XML |
| | `claw_install` | Install APK to device |
| **Build** | `claw_build` | Build debug/release via Gradle |
| | `claw_test` | Run unit or instrumented tests |
| | `claw_lint` | Run Android lint, parse XML report |
| | `claw_gradle` | Run any Gradle task |
| **Dependencies** | `claw_maven_version` | Get latest stable version from Maven Central |
| | `claw_dependency_check` | Audit all deps in `libs.versions.toml` vs Maven Central |
| **Debug** | `claw_symbolicate` | Retrace obfuscated crash stacktraces via R8 |
| **Auth** | `claw_quota` | Check remaining AICode quota |

---

## Architecture

```
Claude Code
    │
    └── android-claw MCP (stdio)
              │
        ┌─────┴──────────────┐
        │                    │
  Gemini REST           AICode gRPC
  (API key)        aicode.googleapis.com:443
  faster, no              │
  Studio needed     GenerateContent
                    + GoogleSearch grounding
                    + FetchQuotaStatus
                          │
                    aida.googleapis.com:443
                       CompleteCode
```

The server picks the best available backend automatically:
- **API key configured** → Gemini REST (fastest, no Studio needed)
- **Studio OAuth / gcloud ADC** → AICode gRPC (grounding, AIDA, quota)
- **`claw_ask_docs`** always uses gRPC for live GoogleSearch grounding

---

## Install

Requires Python 3.11+.

```bash
git clone https://github.com/kariemSeiam/android-claw
cd android-claw
python -m venv .venv && .venv/bin/pip install -e ".[mcp]"
```

Or the one-liner:

```bash
curl -fsSL https://raw.githubusercontent.com/kariemSeiam/android-claw/main/setup.sh | bash
```

---

## Auth

Pick one. The server tries them in priority order:

### Option 1 — Gemini API key (easiest, REST only)

Get a key at [aistudio.google.com/apikey](https://aistudio.google.com/apikey), then:

```bash
.venv/bin/claw config --api-key YOUR_KEY
```

### Option 2 — gcloud ADC (recommended, enables grounding + AIDA)

```bash
gcloud auth application-default login
```

### Option 3 — Android Studio OAuth

Requires Android Studio with the Claw plugin (`plugin2/`). The plugin exposes a local token server on port 9999.

```bash
.venv/bin/claw auth login    # browser OAuth flow
.venv/bin/claw auth device   # device code flow (headless-friendly)
.venv/bin/claw auth status   # verify
```

---

## Claude Code setup

Add to `~/.mcp.json` (global) or `.mcp.json` (per-project):

```json
{
  "mcpServers": {
    "android-claw": {
      "command": "/path/to/android-claw/.venv/bin/python",
      "args": ["/path/to/android-claw/mcp/server.py"],
      "env": {}
    }
  }
}
```

Restart Claude Code. Run `/mcp` to confirm the server is connected and all 21 tools appear.

---

## Usage

```
# Live docs grounded in developer.android.com
> claw_ask_docs: "What changed in WorkManager 2.9?"

# Full AGP 9 upgrade walkthrough using Google's official playbook
> claw_ask_skill: skill_name="agp-agp-9-upgrade" prompt="walk me through upgrading my project"

# Which deps are outdated?
> claw_dependency_check: project_dir="/home/user/MyApp"

# Symbolicate a release crash
> claw_symbolicate: mapping_file="/builds/mapping.txt" stacktrace="at a.b.c(SourceFile:12)"

# Run lint and see the top issues
> claw_lint: project_dir="/home/user/MyApp"
```

---

## Android Skills

14 official migration playbooks from [android/skills](https://github.com/android/skills), installed at `skills/installed/`:

| Skill | Description |
|-------|-------------|
| `agp-agp-9-upgrade` | AGP 9 upgrade guide |
| `camera-camera1-to-camerax` | Camera1 → CameraX migration |
| `device-ai-appfunctions` | On-device AI with App Functions |
| `devtools-android-cli` | Android CLI developer tools |
| `migration-migrate-xml-views-to-jetpack-compose` | XML Views → Jetpack Compose |
| `navigation-navigation-3` | Navigation 3 migration |
| `performance-r8-analyzer` | R8 code shrinking analysis |
| `play-engage-sdk-integration` | Play Engage SDK integration |
| `play-play-billing-library-version-upgrade` | Play Billing library upgrade |
| `profilers-perfetto-sql` | Perfetto SQL profiling |
| `profilers-perfetto-trace-analysis` | Perfetto trace analysis |
| `system-edge-to-edge` | Edge-to-edge display migration |
| `theming-styles` | Material theming and styles |
| `xr-display-glasses-with-jetpack-compose-glimmer` | XR / Compose Glimmer |

Claude Code skills from `~/.claude/skills/` are merged automatically — bundled skills take priority on name collision.

---

## Python SDK

The `src/claw/` package works standalone, without the MCP layer:

```python
from claw.auth import AuthManager
from claw.grpc_client import AICodeClient, GenerationResult

auth = AuthManager()
token = auth.get_token()

with AICodeClient() as client:
    # Standard generation
    result: GenerationResult = client.generate("Explain WorkManager", token=token)
    print(result.text)

    # With live GoogleSearch grounding
    result = client.generate(
        "What is new in Jetpack Compose 1.7?",
        token=token,
        google_search=True,
    )
    print(result.text)
    for source in result.grounding_sources:
        print(" ", source)

# Code completion via AIDA
from claw.aida_client import AIDAClient, CompletionRequest

with AIDAClient() as aida:
    result = aida.complete_code(
        CompletionRequest(
            file_path="app/src/main/MainActivity.kt",
            file_content="class MainActivity : AppCompatActivity() {\n",
            cursor_line=1,
        ),
        token=token,
    )
    print(result.completions[0].text)
```

---

## ADB path resolution

The server resolves ADB in this order:

1. `ANDROID_ADB` environment variable
2. `$ANDROID_HOME/platform-tools/adb`
3. `adb` on `$PATH`
4. `/home/pigo/Android/Sdk/platform-tools/adb` (compile-time fallback)

Override with `"env": { "ANDROID_ADB": "/path/to/adb" }` in the MCP config block.

---

## Project layout

```
android-claw/
├── mcp/
│   └── server.py              # FastMCP server — 21 tools
├── src/claw/
│   ├── auth.py                # AuthManager — 4-source auth + refresh daemon
│   ├── grpc_client.py         # AICodeClient — GenerateContent + GoogleSearch
│   ├── aida_client.py         # AIDAClient — CompleteCode, GenerateCode
│   ├── gemini_client.py       # GeminiClient — REST path (API key)
│   ├── proxy.py               # OpenAI-compatible HTTP proxy
│   └── cli.py                 # `claw` CLI
├── proto/
│   ├── aicode.proto           # PredictionService proto (hand-reversed)
│   ├── aicode_pb2.py          # Generated stubs (committed — no protoc needed)
│   └── aicode_pb2_grpc.py
├── skills/installed/          # 14 Android migration playbooks
├── plugin2/src/               # Android Studio token-server plugin (reference)
├── recon/
│   └── REVERSE_ENGINEERING.md # API discovery notes
├── setup.sh
├── pyproject.toml
└── LICENSE
```

---

## CLI

```bash
.venv/bin/claw ask "How do I implement WorkManager?"
.venv/bin/claw stream "Write a Kotlin coroutine example"
.venv/bin/claw complete src/main/MainActivity.kt --line 15
.venv/bin/claw quota
.venv/bin/claw auth status
.venv/bin/claw skills
```

---

## License

MIT — see [LICENSE](LICENSE).

The `proto/` definitions are derived from protocol buffer descriptions of
Google's public gRPC endpoints. Skills content in `skills/installed/` is from
[android/skills](https://github.com/android/skills) (Apache 2.0).
