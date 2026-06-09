# Android Claw · Reverse Engineering Appendix

> **VENOM∞** · Full internal map of Android Studio Gemini plugin AI services
> Target: Android Studio 2025.3.3/2025.3.4 · Gemini plugin

---

## 1. Bundle Analysis

### Files Analyzed
| File | Size | Purpose |
|------|------|---------|
| `aida_grpc.jar` | ~8MB | AIDA gRPC (shaded netty, protobuf) |
| `aida_proto.jar` | ~1MB | AIDA protobuf definitions |
| `aida_protobuf.jar` | ~500KB | Standard protobuf types |
| `aicode_grpc.jar` | ~3MB | AICode PredictionService gRPC |
| `gemini_plugin_proto.jar` | ~500KB | Bot history, response metadata |
| `aiplugin.jar` | ~25MB | Main Studiobot AI plugin |
| `libv1internal_java_rest.jar` | ~1MB | CloudCode Private REST API |
| `mcp-sdk-libraries.jar` | ~15MB | MCP SDK (Ktor server) |
| `openai-java-client-okhttp-4.21.0.jar` | ~2MB | Direct OpenAI client |
| `anthropic-java-client-okhttp-2.14.0.jar` | ~1MB | Direct Anthropic client |
| `gemini.so.jar` | ~10MB | Native Gemini library |
| `kb_zip/dac.zip` | ~? | Knowledge base corpus |

---

## 2. gRPC Services — AIDA (Android Intelligence Design Assistant)

**Package:** `com.google.labs.aida.proto`
**Shaded gRPC:** `aida.io.grpc.*` (custom shading of io.grpc with netty)

### AIService
```
SERVICE_NAME = "com.google.labs.aida.proto.AIService"

RPC CompleteCode(CompletionRequest) → CompletionResponse
RPC GenerateCode(GenerateCodeRequest) → GenerateCodeResponse
RPC DoConversation(DoConversationRequest) → DoConversationResponse  // streaming
```

**Key Proto Types:**
- `CompletionRequest`: File content, cursor position, edit type, complete code options
- `CompletionRequest.File`: File path, content, language, reason enum
- `CompletionRequest.EditType`: enum
- `GenerateCodeRequest`: Context files, use case, generation chunks, code options
- `GenerateCodeRequest.UseCase`: enum
- `GenerateCodeRequest.ContextFile`: File content for context
- `GenerateCodeRequest.GenerateCodeOptions`: Code transformation options
- `DoConversationRequest`: Conversation chunks, functionality type, client features
- `DoConversationRequest.FunctionalityType`: enum
- `DoConversationRequest.ConversationOptions`: model, safety, etc.
- `DoConversationResponse`: Text/Code/FunctionCall chunks (streaming)

### AidaRetrievalService
```
SERVICE_NAME = "com.google.labs.aida.proto.AidaRetrievalService"

RPC RetrieveFacts(RetrieveFactsRequest) → RetrieveFactsResponse
```

**Key Proto Types:**
- `RetrieveFactsRequest`: Query, corpus IDs, retrieval config
- `RetrieveFactsResponse`: Facts with relevance scores
- `Fact`: Content, source, retrieval metadata
- `RetrievalCorpusId`: Which knowledge corpus to search

### AidaClientEventService
```
SERVICE_NAME = "com.google.labs.aida.proto.AidaClientEventService"

RPC RegisterClientEvent(RegisterClientEventRequest) → RegisterClientEventResponse
```

**Key Proto Types:**
- `RegisterClientEventRequest`: Client event (completion/acceptance/interaction/feedback)
- `CompleteCodeClientEvent`, `GenerateCodeClientEvent`, `DoConversationClientEvent`
- `UserAcceptance`, `UserImpression`, `UserFeedback`, `UserInteraction`, `UserExecution`

### AIDA Inference Config
- `ModelSelectionStrategy`: model choice logic
- `GenerationSample`: token-level generation metadata
- `ResponseMetadata`: inference options, content diagnostics
- `UnaryLatency`, `StreamingLatency`: performance tracking
- `RecitationAction`, `RecitationEnums`: recitation detection

### Auth Model
- `UserTier`: user tier enum (free/paid/etc.)
- `RequestMetadata`: session management

---

## 3. gRPC Services — AICode PredictionService

**Package:** `com.google.gca.aicode`
**Standard gRPC:** `io.grpc.*` (NOT shaded)

### PredictionService
```
SERVICE_NAME = "com.google.gca.aicode.PredictionService"

RPC StreamGenerateContent(GenerateContentRequest) → GenerateContentResponse  // server-streaming
RPC GenerateContent(GenerateContentRequest) → GenerateContentResponse         // unary
RPC BidiGenerateContent(BidiGenerateContentClientMessage) → BidiGenerateContentServerMessage  // bidi
RPC FetchQuotaStatus(FetchQuotaStatusRequest) → FetchQuotaStatusResponse
```

This is Google's Gemini GenerateContent API — identical to `aiplatform.googleapis.com` but running through the Studio backend.

**Key Proto Types:**
- `GenerateContentRequest`: Contents, tools, safety settings, generation config, system instructions
- `GenerateContentResponse`: Candidates, prompt feedback, usage metadata
- `Content`: Role + Parts (text, code, file_data, function_call, function_response)
- `Part`: TextBlock, CodeBlock, FileData, FunctionCall, FunctionResponse, ExecutableCode, CodeExecutionResult
- `Tool`: FunctionDeclarations, GoogleSearch, CodeExecution, Retrieval
- `ToolConfig`: Function calling config
- `GenerationConfig`: Temperature, top_p, top_k, max_output_tokens, stop_sequences, response_mime_type
- `SafetySetting`: Category + threshold
- `Schema`: OpenAPI-like structured output schema

### TelemetryService
```
SERVICE_NAME = "com.google.gca.aicode.TelemetryService"

RPC SendTelemetry(SendTelemetryRequest) → SendTelemetryResponse
```

---

## 4. Gemini Plugin Proto — Bot History

**Package:** `com.android.studio.ml.proto`

### BotHistoryEntry
Full conversation history model:
- `Block`: TextBlock, CodeBlock, ThoughtBlock, ToolCallBlock, ErrorBlock, FileChange, etc.
- `Attachment`: Image, PlanComments (Markdown artifacts)
- `Block.CodeBlock`: Code fragments with types (DIFF, FULL, CODEBLOCK)
- `Block.ToolCallBlock`: Tool name + args
- `Block.FileChange`: File modifications
- `ResponseMetadata`: model used, inference options
- `PromptMetadata`: inline references
- `ModelId`: model identifier

---

## 5. CloudCode Private REST API

**Package:** `com.google.api.services.cloudcode_pa.v1internal`

### AgentPlugins
```
GET /v1internal/AgentPlugins.List   → list available agent plugins
GET /v1internal/AgentPlugins.Get    → get specific agent plugin
```

**Auth:** Google OAuth via `libgoogle_auth_intellij_lib.jar`

---

## 6. MCP SDK

**Package:** Ktor-based MCP server libraries
- Full MCP server implementation
- Can host and consume MCP tools
- Ktor CIO engine for async HTTP

---

## 7. Direct Model Clients

### OpenAI Client (4.21.0)
- `com.openai.services.blocking.*` — blocking OpenAI API calls
- `com.openai.azure.*` — Azure OpenAI support
- Full chat completions, embeddings, etc.

### Anthropic Client (2.14.0)
- `com.anthropic.models.messages.*` — Messages API
- `com.anthropic.models.messages.batches.*` — Batch processing
- Direct Claude access from within Android Studio

---

## 8. Auth Flow (Inferred)

```
Google OAuth (IntelliJ Account)
    ↓
libgoogle_auth_intellij_lib.jar
    ↓
OAuth2 Token (Google Cloud)
    ↓
AIDA gRPC (aida.io.grpc with auth header)
AICode gRPC (Bearer token in metadata)
CloudCode REST (Bearer token)
```

- `ApplicationDefaultCredential` — ADC-based auth
- `AuthorizationCodeFlowWithState` — OAuth flow
- Cloud Resource Manager API for project discovery

---

## 9. Attack Surface Summary

| Vector | Protocol | Port/Transport | Auth Needed |
|--------|----------|---------------|-------------|
| AIService | gRPC (shaded) | HTTPS/443 | Google OAuth |
| AidaRetrievalService | gRPC (shaded) | HTTPS/443 | Google OAuth |
| PredictionService | gRPC (standard) | HTTPS/443 | Google OAuth |
| CloudCode Private API | REST/JSON | HTTPS/443 | Google OAuth |
| MCP SDK | Ktor HTTP | localhost:? | None (local) |
| OpenAI Client | REST/JSON | external | API key |
| Anthropic Client | REST/JSON | external | API key |

## 10. Android Skills Surface

14 skills from `github.com/android/skills` (SKILL.md format):
- `android-cli` — entry point, CLI orchestration
- `appfunctions` — on-device agent framework (Android's MCP)
- `agp-9-upgrade` — build system
- `camera1-to-camerax` — camera migration
- `navigation-3` — type-safe navigation
- `r8-analyzer` — code shrinking
- `perfetto-sql/trace-analysis` — profiling
- `edge-to-edge` — system UI
- `engage-sdk/billing` — Play services
- `migrate-xml-views-to-jetpack-compose` — Compose migration
- `styles` — theming
- `display-glasses-with-jetpack-compose-glimmer` — XR development
