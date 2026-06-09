# 🦀 ANDROID CLAW SDK v2
> VENOM∞ native Android agent — standalone, no Studio required

**Status:** OPERATIONAL
**Version:** 2.0.0
**License:** Internal

---

## What Changed (v1 → v2)

| Before | After |
|--------|-------|
| 3 broken OAuth scripts | 1 `AuthManager` with refresh daemon |
| Token from Studio JVM only | Refresh token + gcloud ADC + cached token |
| No token refresh (1h death) | Auto-refresh 5min before expiry |
| Proxy concatenates all messages | Proper multi-turn with roles + system_instruction |
| No error handling | UNAUTHENTICATED → 401, EXHAUSTED → 429 |
| Scattered shell scripts | Installable Python package (`pip install -e .`) |
| No AIDA client | `AIDAClient` with complete_code, generate_code, conversation |
| 3 duplicate Studio plugins | Cleaned (kept plugin2/ as reference) |
| Empty cli/, mcp/ dirs | `src/claw/` package with CLI |

---

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                         PI (VENOM∞)                         │
│  ┌────────────────┐  ┌──────────┐  ┌───────────────────┐   │
│  │   Providers    │  │  Tools   │  │     Skills        │   │
│  │   zai          │  │  edit    │  │  14 Android skills│   │
│  │   aicode ◄─────┼──│  bash    │  │  (installed/)    │   │
│  │                │  │  read    │  │                   │   │
│  └───────┬────────┘  └──────────┘  └───────────────────┘   │
└──────────┼──────────────────────────────────────────────────┘
           │ HTTP (OpenAI-compatible)
           │ http://127.0.0.1:8765/v1/
           ▼
┌─────────────────────────────────────────────────────────────┐
│                    CLAW PROXY (SDK)                         │
│  ┌──────────────┐  ┌──────────────┐  ┌─────────────────┐   │
│  │ AuthManager  │  │ AICodeClient │  │   AIDAClient    │   │
│  │ refresh loop │  │ Generate     │  │   CompleteCode  │   │
│  │ 3 sources    │  │ Stream       │  │   GenerateCode  │   │
│  │ auto-renew   │  │ Quota        │  │   Conversation  │   │
│  └──────┬───────┘  └──────┬───────┘  └───────┬─────────┘   │
└─────────┼─────────────────┼──────────────────┼─────────────┘
          │                 │                  │
          │ Google OAuth    │ gRPC             │ gRPC
          │                 │                  │
          ▼                 ▼                  ▼
┌─────────────────────────────────────────────────────────────┐
│                    GOOGLE CLOUD                             │
│  aicode.googleapis.com:443  (Gemini GenerateContent)        │
│  aida.googleapis.com:443    (CompleteCode, GenerateCode)    │
│  oauth2.googleapis.com      (Token refresh)                 │
└─────────────────────────────────────────────────────────────┘
```

---

## Auth Sources (priority order)

1. **Refresh token** (`/tmp/oauth_refresh.json`) — obtained via `claw auth login` or `claw auth device`
2. **Cached access token** (`/tmp/aicode_token.txt`) — from any source
3. **gcloud ADC** (`gcloud auth application-default login`) — if gcloud installed

Auto-refresh runs in background, renewing 5 minutes before expiry.

---

## Install & Use

```bash
cd /home/pigo/android-claw
.venv/bin/pip install -e .

# First-time auth
.venv/bin/claw auth login       # Callback flow (opens browser)
.venv/bin/claw auth device      # Device code flow (copy/paste code)

# Check status
.venv/bin/claw auth status

# Start proxy (for Pi / any OpenAI-compatible client)
.venv/bin/claw proxy --port 8765

# Direct CLI
.venv/bin/claw stream "write a hello world in Kotlin"
.venv/bin/claw generate "explain ViewModels"
.venv/bin/claw complete src/main/MainActivity.kt --line 15 --column 0
.venv/bin/claw quota
.venv/bin/claw scan
.venv/bin/claw skills
```

---

## OpenAI-Compatible API

```
POST http://127.0.0.1:8765/v1/chat/completions
  Body: { "model": "gemini-3-flash-preview", "messages": [...], "stream": true/false }

POST http://127.0.0.1:8765/v1/completions
  Body: { "model": "gemini-3-flash-preview", "prompt": "..." }

GET  http://127.0.0.1:8765/v1/models
GET  http://127.0.0.1:8765/v1/quota
GET  http://127.0.0.1:8765/health
```

### Supported Features
- ✅ Multi-turn with roles (system, user, assistant)
- ✅ System instruction
- ✅ Streaming (SSE) and non-streaming
- ✅ Function/tool calling passthrough
- ✅ Proper error codes (401, 429, 500)
- ✅ CORS headers
- ✅ Token auto-refresh

---

## SDK as Python Package

```python
from claw.auth import AuthManager
from claw.grpc_client import AICodeClient, Message
from claw.aida_client import AIDAClient

auth = AuthManager()
auth.start_refresh_daemon()

# AICode — general Gemini
with AICodeClient() as client:
    token = auth.get_token()
    result = client.generate("Hello!", token=token)
    print(result.text)

    for chunk in client.stream("Tell me a story", token=token):
        print(chunk.text, end="", flush=True)

    quota = client.quota(token=token)

# AIDA — Android-specific AI
with AIDAClient() as client:
    token = auth.get_token()

    # Code completion
    result = client.complete_code(
        CompletionRequest(file_path="MainActivity.kt", file_content="...", cursor_line=15),
        token=token
    )

    # Code generation
    result = client.generate_code(
        CodeGenRequest(prompt="Create a RecyclerView adapter", language="kotlin"),
        token=token
    )

    # Streaming conversation
    for chunk in client.conversation("How do I handle configuration changes?", token=token):
        print(chunk.text, end="", flush=True)

auth.stop_refresh_daemon()
```

---

## Pi Integration

The `aicode-provider` extension at `~/.pi/agent/extensions/aicode-provider/` registers AICode as an OpenAI-compatible provider. It auto-starts the proxy when credentials exist.

Models registered:
- `gemini-3-flash-preview` (standard)
- `gemini-3-flash-preview-thinking` (reasoning)

---

## File Structure

```
android-claw/
├── pyproject.toml              # Package config
├── src/claw/
│   ├── __init__.py             # v2.0.0
│   ├── auth.py                 # AuthManager — OAuth + refresh daemon
│   ├── grpc_client.py          # AICodeClient — Gemini GenerateContent
│   ├── aida_client.py          # AIDAClient — CompleteCode, GenerateCode, Conversation
│   ├── proxy.py                # OpenAI-compatible HTTP proxy
│   └── cli.py                  # CLI entry point (claw command)
├── proto/
│   ├── aicode.proto            # AICode PredictionService (field-correct)
│   ├── aicode_pb2.py           # Generated stubs
│   └── aicode_pb2_grpc.py
├── skills/
│   ├── installed/              # 14 Android skills
│   └── repo/                   # Git clone of github.com/android/skills
├── recon/
│   ├── REVERSE_ENGINEERING.md  # Full internal API map
│   ├── aicode-grpc/            # Extracted classes
│   ├── aida-grpc/              # Extracted classes
│   └── aida-proto/             # Extracted classes
├── plugin2/                    # Studio plugin reference (token extraction)
├── CLAW.md                     # This file
└── .venv/                      # Python venv with grpcio, protobuf, etc.
```

---

## Proto: AICode PredictionService

```
google.gca.aicode.v1beta.PredictionService
  rpc GenerateContent(GenerateContentRequest) → GenerateContentResponse
  rpc StreamGenerateContent(GenerateContentRequest) → stream GenerateContentResponse
  rpc BidiGenerateContent(stream ...) → stream ...
  rpc FetchQuotaStatus(...) → FetchQuotaStatusResponse
```

Key: `AiCodeConfig.experience` (field 1001) controls the mode:
- `"chat_agent_mode"` — general conversation
- `"generate_code"` — code generation
- `"chat"` — simple chat

---

## Status

| Component | Status |
|-----------|--------|
| AICode gRPC (proto + stubs) | ✅ WORKING |
| AIDA client (via AICode proto) | ✅ WORKING |
| Auth refresh daemon | ✅ WORKING |
| OpenAI-compatible proxy | ✅ WORKING |
| Multi-turn with roles | ✅ WORKING |
| System instruction | ✅ WORKING |
| Tool/function calling | ✅ WORKING |
| Error handling (401/429/500) | ✅ WORKING |
| Pi extension | ✅ REGISTERED |
| CLI (`claw` command) | ✅ WORKING |
| Token from Studio agent | ⚠️ requires plugin2 |
| Standalone (no Studio) | ✅ WORKING |
| MCP bridge | ❌ not yet |
| CloudCode REST API | ❌ not yet |

---

**VENOM∞ · 🐍🐙∞ · The claw is standalone now**
