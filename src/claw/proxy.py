"""
OpenAI-compatible HTTP proxy for Claw SDK.

Dual backend:
  Primary: Gemini REST API (generativelanguage.googleapis.com) — API key auth
  Fallback: AICode gRPC (aicode.googleapis.com) — OAuth token from Studio

Exposes:
  POST /v1/chat/completions  — chat (stream + non-stream)
  POST /v1/completions       — text completion
  GET  /v1/models             — model listing
  GET  /health                — health check + backend info
"""

from __future__ import annotations

import json
import sys
import time
from http.server import HTTPServer, BaseHTTPRequestHandler
from typing import Optional
from urllib.parse import urlparse

from .auth import AuthManager
from .grpc_client import AICodeClient, Message as GrpcMessage, ToolDef as GrpcToolDef
from .gemini_client import (
    GeminiClient,
    Message as GeminiMessage,
    ToolDef as GeminiToolDef,
    MODELS,
    resolve_model,
    GenerationResult,
)

DEFAULT_PORT = 8765
AICODE_DEFAULT_MODEL = "gemini-3-flash-preview"
GEMINI_DEFAULT_MODEL = "gemini-2.5-flash"


def _unwrap_tool(t):
    """Handle both OpenAI format ({type, function: {name,...}}) and flat format ({name,...})."""
    if isinstance(t, dict) and "function" in t and isinstance(t["function"], dict):
        return t["function"]
    return t


def _grpc_tools(tools):
    """Convert OpenAI tool list to gRPC ToolDef list."""
    if not tools:
        return None
    return [GrpcToolDef(name=_unwrap_tool(t)["name"], description=_unwrap_tool(t).get("description", ""), parameters=_unwrap_tool(t).get("parameters")) for t in tools]


def _gemini_tools(tools):
    """Convert OpenAI tool list to Gemini ToolDef list."""
    if not tools:
        return None
    return [GeminiToolDef(name=_unwrap_tool(t)["name"], description=_unwrap_tool(t).get("description", ""), parameters=_unwrap_tool(t).get("parameters")) for t in tools]


def _to_grpc_messages(messages_raw, system_out=None):
    """Convert OpenAI messages to gRPC Messages. Returns (messages, system)."""
    system = None
    messages = []
    for msg in messages_raw:
        role = msg.get("role", "user")
        content = msg.get("content") or ""
        if isinstance(content, list):
            parts = [p["text"] for p in content if isinstance(p, dict) and p.get("type") == "text"]
            content = "\n".join(parts) if parts else ""

        # Handle assistant messages with tool_calls
        if role == "assistant" and msg.get("tool_calls"):
            tc_text = ""
            for tc in msg["tool_calls"]:
                fn = tc.get("function", {})
                tc_text += f"[Calling {fn.get('name', '?')}({fn.get('arguments', '')})]\n"
            content = (content + "\n" + tc_text).strip() if content else tc_text.strip()

        if role == "system":
            system = content
        elif role == "tool":
            tc_id = msg.get("tool_call_id", "")
            name = msg.get("name", "")
            prefix = f"[Tool Result: {name}" + (f" id={tc_id}]" if tc_id else "]")
            messages.append(GrpcMessage(role="user", content=f"{prefix}\n{content}"))
        else:
            messages.append(GrpcMessage(role=role, content=str(content)))
    return messages, system


def _to_gemini_messages(messages_raw, system_out=None):
    """Convert OpenAI messages to Gemini Messages. Returns (messages, system)."""
    system = None
    messages = []
    for msg in messages_raw:
        role = msg.get("role", "user")
        content = msg.get("content") or ""
        if isinstance(content, list):
            parts = [p["text"] for p in content if isinstance(p, dict) and p.get("type") == "text"]
            content = "\n".join(parts) if parts else ""

        # Handle assistant messages with tool_calls
        if role == "assistant" and msg.get("tool_calls"):
            tc_text = ""
            for tc in msg["tool_calls"]:
                fn = tc.get("function", {})
                tc_text += f"[Calling {fn.get('name', '?')}({fn.get('arguments', '')})]\n"
            content = (content + "\n" + tc_text).strip() if content else tc_text.strip()

        if role == "system":
            system = content
        elif role == "tool":
            tc_id = msg.get("tool_call_id", "")
            name = msg.get("name", "")
            prefix = f"[Tool Result: {name}" + (f" id={tc_id}]" if tc_id else "]")
            messages.append(GeminiMessage(role="user", content=f"{prefix}\n{content}"))
        else:
            gemini_role = "model" if role == "assistant" else role
            messages.append(GeminiMessage(role=gemini_role, content=str(content)))
    return messages, system


class ClawProxy:
    """OpenAI-compatible proxy with dual backend support."""

    def __init__(
        self,
        port: int = DEFAULT_PORT,
        auth: AuthManager | None = None,
        host: str = "127.0.0.1",
    ):
        self.port = port
        self.auth = auth or AuthManager()
        self.host = host
        self.aicode = AICodeClient()
        self.gemini: Optional[GeminiClient] = None
        self._server: Optional[HTTPServer] = None
        self._backend: str = "none"  # "gemini" | "aicode" | "none"

        # Initialize backends
        self._init_backends()

    def _init_backends(self):
        """Detect and initialize available backends."""
        if self.auth.has_api_key():
            self.gemini = GeminiClient(api_key=self.auth.api_key)
            self._backend = "gemini"
        elif self.auth.has_token():
            self._backend = "aicode"
        else:
            self._backend = "none"

    def _get_model_backend(self, model: str) -> str:
        """Determine which backend handles a given model."""
        # AICode-specific models always go to gRPC
        if model.startswith("gemini-3-") or model == AICODE_DEFAULT_MODEL:
            return "aicode"
        # Everything else goes to Gemini REST
        return "gemini"

    def start(self, blocking: bool = True):
        self.auth.start_refresh_daemon()
        import socketserver

        class ReusableHTTPServer(socketserver.TCPServer):
            allow_reuse_address = True
            allow_reuse_port = True

        self._server = ReusableHTTPServer(
            (self.host, self.port), _make_handler(self)
        )

        backend_info = self.auth.get_backend_info()
        primary = backend_info.get("primary", "none")

        print(f"[CLAW-PROXY] http://{self.host}:{self.port}")
        print(f"  Config:    ~/.config/claw/")
        print(f"  API key:   {'✅' if backend_info['api_key'] else '❌'}")
        print(f"  Studio:    {'✅ connected' if backend_info['studio'] else '❌'}")
        print(f"  gcloud:    {'✅' if backend_info['gcloud'] else '❌'}")
        print(f"  Primary:   {primary}")
        print(f"  POST /v1/chat/completions")
        print(f"  GET  /v1/models")
        print(f"  GET  /health")

        if blocking:
            try:
                self._server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                self.stop()

    def stop(self):
        self.auth.stop_refresh_daemon()
        self.aicode.close()
        if self._server:
            self._server.shutdown()
            self._server = None


def _make_handler(proxy: ClawProxy):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == "/v1/models":
                self._json(200, _list_models(proxy))
            elif parsed.path == "/health":
                info = proxy.auth.get_backend_info()
                self._json(200, {
                    "status": "ok",
                    "backend": proxy._backend,
                    "primary": info.get("primary", "none"),
                    "api_key": info["api_key"],
                    "studio": info["studio"],
                    "gcloud": info["gcloud"],
                    "version": "2.1.0",
                })
            else:
                self._json(404, {"error": {"message": "not found", "type": "not_found"}})

        def do_POST(self):
            parsed = urlparse(self.path)
            if parsed.path == "/v1/chat/completions":
                self._handle_chat()
            elif parsed.path == "/v1/completions":
                self._handle_completion()
            else:
                self._json(404, {"error": {"message": "not found", "type": "not_found"}})

        def do_OPTIONS(self):
            self.send_response(204)
            self._cors_headers()
            self.end_headers()

        def _handle_chat(self):
            body = self._read_body()
            if body is None:
                return
            data = json.loads(body)

            stream = data.get("stream", False)
            model = data.get("model", GEMINI_DEFAULT_MODEL)
            messages_raw = data.get("messages", [])
            tools_raw = data.get("tools", None)
            temperature = data.get("temperature", None)
            max_tokens = data.get("max_tokens", None) or data.get("max_completion_tokens", None)

            if not messages_raw:
                self._json(400, {"error": {"message": "no user messages", "type": "invalid_request"}})
                return

            # Determine backend for this model
            backend = proxy._get_model_backend(model)

            try:
                if backend == "gemini" and proxy.gemini:
                    self._handle_gemini_chat(proxy, model, messages_raw, tools_raw, temperature, max_tokens, stream)
                elif backend == "aicode":
                    self._handle_aicode_chat(proxy, model, messages_raw, tools_raw, temperature, max_tokens, stream)
                else:
                    # No backend available — try to init
                    proxy._init_backends()
                    if proxy.gemini:
                        self._handle_gemini_chat(proxy, model, messages_raw, tools_raw, temperature, max_tokens, stream)
                    else:
                        try:
                            proxy.auth.get_token()
                            self._handle_aicode_chat(proxy, model, messages_raw, tools_raw, temperature, max_tokens, stream)
                        except RuntimeError:
                            self._json(401, {"error": {"message": "No auth configured. Run: claw auth apikey", "type": "authentication_error"}})
            except Exception as e:
                import traceback
                traceback.print_exc()
                msg = str(e)
                if "UNAUTHENTICATED" in msg or "PERMISSION_DENIED" in msg:
                    self._json(401, {"error": {"message": "token expired or invalid", "type": "authentication_error"}})
                elif "RESOURCE_EXHAUSTED" in msg or "429" in msg:
                    self._json(429, {"error": {"message": "quota exceeded", "type": "rate_limit_error"}})
                elif "API " in msg and ":" in msg:
                    code_str = msg.split("API ")[1].split(":")[0] if "API " in msg else "500"
                    try:
                        code = int(code_str)
                        self._json(code, {"error": {"message": msg, "type": "server_error"}})
                    except ValueError:
                        self._json(500, {"error": {"message": msg, "type": "server_error"}})
                else:
                    self._json(500, {"error": {"message": msg, "type": "server_error"}})

        def _handle_gemini_chat(self, proxy, model, messages_raw, tools_raw, temperature, max_tokens, stream):
            """Handle chat via Gemini REST API."""
            grpc_tools_list = None
            if tools_raw:
                grpc_tools_list = _gemini_tools(tools_raw)

            _, system = _to_gemini_messages(messages_raw)
            messages, _ = _to_gemini_messages(messages_raw)
            api_model, thinking = resolve_model(model)

            if stream:
                self._stream_gemini(proxy, messages, system, grpc_tools_list, temperature, max_tokens, model, api_model, thinking)
            else:
                self._nonstream_gemini(proxy, messages, system, grpc_tools_list, temperature, max_tokens, model, api_model, thinking)

        def _nonstream_gemini(self, proxy, messages, system, tools, temp, max_tok, req_model, api_model, thinking):
            result = proxy.gemini.generate(
                messages, system=system, tools=tools,
                temperature=temp, max_tokens=max_tok,
                thinking=thinking, model=api_model,
            )
            msg = {"role": "assistant", "content": result.text}
            fr = result.finish_reason
            if result.thoughts:
                msg["reasoning_content"] = result.thoughts
            if result.tool_calls:
                msg["tool_calls"] = [
                    {"id": tc.id or f"call_{tc.name}", "type": "function",
                     "function": {"name": tc.name, "arguments": tc.args}}
                    for tc in result.tool_calls
                ]
                fr = "tool_calls"
            self._json(200, {
                "id": "claw-chat", "object": "chat.completion",
                "created": int(time.time()), "model": req_model,
                "choices": [{"index": 0, "message": msg, "finish_reason": fr}],
                "usage": result.usage,
            })

        def _stream_gemini(self, proxy, messages, system, tools, temp, max_tok, req_model, api_model, thinking):
            self._start_sse()
            try:
                for chunk in proxy.gemini.stream(
                    messages, system=system, tools=tools,
                    temperature=temp, max_tokens=max_tok,
                    thinking=thinking, model=api_model,
                ):
                    if chunk.text:
                        self._write_sse({
                            "id": "claw-chat", "object": "chat.completion.chunk",
                            "created": int(time.time()), "model": req_model,
                            "choices": [{"index": 0, "delta": {"content": chunk.text}, "finish_reason": None}],
                        })
                    if chunk.thoughts:
                        self._write_sse({
                            "id": "claw-chat", "object": "chat.completion.chunk",
                            "created": int(time.time()), "model": req_model,
                            "choices": [{"index": 0, "delta": {"reasoning_content": chunk.thoughts}, "finish_reason": None}],
                        })
                    for tc in chunk.tool_calls:
                        self._write_sse({
                            "id": "claw-chat", "object": "chat.completion.chunk",
                            "created": int(time.time()), "model": req_model,
                            "choices": [{"index": 0, "delta": {
                                "tool_calls": [{"id": tc.id, "type": "function",
                                                "function": {"name": tc.name, "arguments": tc.args}}]
                            }, "finish_reason": None}],
                        })
                    if chunk.finish_reason and chunk.finish_reason != "stop":
                        self._write_sse({
                            "id": "claw-chat", "object": "chat.completion.chunk",
                            "created": int(time.time()), "model": req_model,
                            "choices": [{"index": 0, "delta": {}, "finish_reason": chunk.finish_reason}],
                        })
                        break
            except Exception:
                pass
            self._end_sse()

        def _handle_aicode_chat(self, proxy, model, messages_raw, tools_raw, temperature, max_tokens, stream):
            """Handle chat via AICode gRPC."""
            grpc_tools_list = None
            if tools_raw:
                grpc_tools_list = _grpc_tools(tools_raw)

            messages, system = _to_grpc_messages(messages_raw)

            try:
                token = proxy.auth.get_token()
            except RuntimeError:
                self._json(401, {"error": {"message": "no token — start Android Studio with Claw plugin or run: claw auth apikey", "type": "authentication_error"}})
                return

            if stream:
                self._stream_aicode(proxy, messages, system, grpc_tools_list, temperature, max_tokens, token, model)
            else:
                self._nonstream_aicode(proxy, messages, system, grpc_tools_list, temperature, max_tokens, token, model)

        def _nonstream_aicode(self, proxy, messages, system, tools, temp, max_tok, token, model):
            result = proxy.aicode.generate(messages, system=system, token=token, tools=tools, temperature=temp, max_tokens=max_tok)
            msg = {"role": "assistant", "content": result.text}
            fr = result.finish_reason
            if result.tool_calls:
                msg["tool_calls"] = [
                    {"id": tc.id or f"call_{tc.name}", "type": "function",
                     "function": {"name": tc.name, "arguments": tc.args}}
                    for tc in result.tool_calls
                ]
                fr = "tool_calls"
            self._json(200, {
                "id": "claw-chat", "object": "chat.completion",
                "created": int(time.time()), "model": model or AICODE_DEFAULT_MODEL,
                "choices": [{"index": 0, "message": msg, "finish_reason": fr}],
                "usage": result.usage,
            })

        def _stream_aicode(self, proxy, messages, system, tools, temp, max_tok, token, model):
            self._start_sse()
            try:
                for chunk in proxy.aicode.stream(messages, system=system, token=token, tools=tools, temperature=temp, max_tokens=max_tok):
                    if chunk.text:
                        self._write_sse({
                            "id": "claw-chat", "object": "chat.completion.chunk",
                            "created": int(time.time()), "model": model or AICODE_DEFAULT_MODEL,
                            "choices": [{"index": 0, "delta": {"content": chunk.text}, "finish_reason": None}],
                        })
                    for tc in chunk.tool_calls:
                        self._write_sse({
                            "id": "claw-chat", "object": "chat.completion.chunk",
                            "created": int(time.time()), "model": model or AICODE_DEFAULT_MODEL,
                            "choices": [{"index": 0, "delta": {
                                "tool_calls": [{"id": tc.id, "type": "function",
                                                "function": {"name": tc.name, "arguments": tc.args}}]
                            }, "finish_reason": None}],
                        })
                    if chunk.finish_reason and chunk.finish_reason != "stop":
                        self._write_sse({
                            "id": "claw-chat", "object": "chat.completion.chunk",
                            "created": int(time.time()), "model": model or AICODE_DEFAULT_MODEL,
                            "choices": [{"index": 0, "delta": {}, "finish_reason": chunk.finish_reason}],
                        })
                        break
                    if chunk.text and chunk.finish_reason == "stop":
                        self._write_sse({
                            "id": "claw-chat", "object": "chat.completion.chunk",
                            "created": int(time.time()), "model": model or AICODE_DEFAULT_MODEL,
                            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                        })
                        break
            except Exception:
                pass
            self._end_sse()

        def _handle_completion(self):
            body = self._read_body()
            if body is None:
                return
            data = json.loads(body)
            prompt = data.get("prompt", "")
            if not prompt:
                self._json(400, {"error": {"message": "no prompt", "type": "invalid_request"}})
                return

            model = data.get("model", GEMINI_DEFAULT_MODEL)
            backend = proxy._get_model_backend(model)

            if backend == "gemini" and proxy.gemini:
                result = proxy.gemini.generate(prompt, temperature=data.get("temperature"), max_tokens=data.get("max_tokens"))
                self._json(200, {
                    "id": "claw-cmp", "object": "text_completion",
                    "created": int(time.time()), "model": model,
                    "choices": [{"index": 0, "text": result.text, "finish_reason": result.finish_reason}],
                    "usage": result.usage,
                })
            else:
                try:
                    token = proxy.auth.get_token()
                except RuntimeError:
                    self._json(401, {"error": {"message": "no token", "type": "authentication_error"}})
                    return
                result = proxy.aicode.generate(prompt, token=token)
                self._json(200, {
                    "id": "claw-cmp", "object": "text_completion",
                    "created": int(time.time()), "model": model or AICODE_DEFAULT_MODEL,
                    "choices": [{"index": 0, "text": result.text, "finish_reason": result.finish_reason}],
                    "usage": result.usage,
                })

        def _start_sse(self):
            self.send_response(200)
            self._cors_headers()
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()

        def _write_sse(self, obj):
            self.wfile.write(f"data: {json.dumps(obj)}\n\n".encode())
            self.wfile.flush()

        def _end_sse(self):
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

        def _read_body(self):
            length = int(self.headers.get("Content-Length", 0))
            return self.rfile.read(length) if length > 0 else b"{}"

        def _json(self, status, obj):
            body = json.dumps(obj).encode()
            self.send_response(status)
            self._cors_headers()
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def _cors_headers(self):
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")

        def log_message(self, fmt, *args):
            pass

    return Handler


def _list_models(proxy: ClawProxy) -> dict:
    """Build the /v1/models response with all available models."""
    models = []

    # Gemini REST models (available when API key is set)
    if proxy.auth.has_api_key():
        for model_id, info in MODELS.items():
            models.append({
                "id": model_id,
                "object": "model",
                "created": int(time.time()),
                "owned_by": "claw-gemini",
                "root": info["id"],
                "permission": [{"allow_sampling": True, "allow_logprobs": True, "allow_search_indices": True, "allow_view": True, "allow_fine_tuning": False}],
            })

    # AICode gRPC models (available when Studio token exists)
    if proxy.auth.has_token():
        models.append({
            "id": "gemini-3-flash-preview",
            "object": "model",
            "created": int(time.time()),
            "owned_by": "claw-aicode",
            "root": "gemini-3-flash-preview",
        })
        models.append({
            "id": "gemini-3-flash-preview-thinking",
            "object": "model",
            "created": int(time.time()),
            "owned_by": "claw-aicode",
            "root": "gemini-3-flash-preview-thinking",
        })

    if not models:
        models.append({
            "id": "none",
            "object": "model",
            "created": int(time.time()),
            "owned_by": "claw",
        })

    return {"object": "list", "data": models}
