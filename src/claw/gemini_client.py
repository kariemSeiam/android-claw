"""
Gemini REST client — public Google Generative AI API.

Works standalone with an API key. No Studio needed.
No gRPC dependency (pure REST + JSON streaming).

Endpoint: https://generativelanguage.googleapis.com/v1beta/
Models: gemini-2.5-flash, gemini-2.5-pro, gemini-2.0-flash, etc.

This is the PRIMARY backend for Claw when an API key is configured.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Generator, Optional
from urllib.request import Request, urlopen
from urllib.error import HTTPError


DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

# ── Model registry ─────────────────────────────────────────────

MODEL_DEFAULT = "gemini-2.5-flash"

MODELS = {
    # Current stable
    "gemini-2.5-flash": {
        "id": "gemini-2.5-flash",
        "display": "Gemini 2.5 Flash",
        "reasoning": False,
        "context_window": 1048576,
        "max_output": 65536,
    },
    "gemini-2.5-pro": {
        "id": "gemini-2.5-pro",
        "display": "Gemini 2.5 Pro",
        "reasoning": False,
        "context_window": 1048576,
        "max_output": 65536,
    },
    # Thinking variants
    "gemini-2.5-flash-thinking": {
        "id": "gemini-2.5-flash",
        "display": "Gemini 2.5 Flash (Thinking)",
        "reasoning": True,
        "context_window": 1048576,
        "max_output": 65536,
    },
    "gemini-2.5-pro-thinking": {
        "id": "gemini-2.5-pro",
        "display": "Gemini 2.5 Pro (Thinking)",
        "reasoning": True,
        "context_window": 1048576,
        "max_output": 65536,
    },
    # Legacy
    "gemini-2.0-flash": {
        "id": "gemini-2.0-flash",
        "display": "Gemini 2.0 Flash",
        "reasoning": False,
        "context_window": 1048576,
        "max_output": 8192,
    },
    "gemini-2.0-flash-lite": {
        "id": "gemini-2.0-flash-lite",
        "display": "Gemini 2.0 Flash Lite",
        "reasoning": False,
        "context_window": 1048576,
        "max_output": 8192,
    },
}

# Model alias mapping (what Pi sends → what Gemini API expects)
MODEL_ALIASES = {
    "gemini-2.5-flash": "gemini-2.5-flash",
    "gemini-2.5-pro": "gemini-2.5-pro",
    "gemini-2.5-flash-thinking": "gemini-2.5-flash",
    "gemini-2.5-pro-thinking": "gemini-2.5-pro",
    "gemini-2.0-flash": "gemini-2.0-flash",
    "gemini-2.0-flash-lite": "gemini-2.0-flash-lite",
}


def resolve_model(model: str) -> tuple[str, bool]:
    """Resolve a model name to (api_model_id, thinking_enabled)."""
    if model in MODELS:
        info = MODELS[model]
        return info["id"], info["reasoning"]
    # Direct pass-through
    return model, False


@dataclass
class Message:
    role: str
    content: str


@dataclass
class ToolCall:
    name: str
    args: str
    id: str = ""


@dataclass
class ToolDef:
    name: str
    description: str
    parameters: dict | None = None


@dataclass
class GenerationResult:
    text: str = ""
    thoughts: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = "stop"
    usage: dict = field(default_factory=dict)
    model: str = ""


class GeminiClient:
    """Public Gemini API client — REST, no gRPC, works standalone."""

    def __init__(
        self,
        api_key: str = "",
        base_url: str = DEFAULT_BASE_URL,
        model: str = MODEL_DEFAULT,
    ):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model

    def _url(self, method: str, stream: bool = False, model: str = "") -> str:
        m = model or self.model
        action = "streamGenerateContent" if stream else "generateContent"
        s = "&alt=sse" if stream else ""
        return f"{self.base_url}/models/{m}:{method}?key={self.api_key}{s}"

    def _build_body(
        self,
        messages: list[Message],
        system: str | None = None,
        tools: list[ToolDef] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        thinking: bool = False,
    ) -> dict:
        contents = []
        for msg in messages:
            contents.append({"role": msg.role, "parts": [{"text": msg.content}]})

        body: dict = {"contents": contents}

        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}

        if tools:
            tool_decls = []
            for td in tools:
                fd = {"name": td.name, "description": td.description}
                if td.parameters:
                    fd["parameters"] = td.parameters
                tool_decls.append(fd)
            body["tools"] = [{"functionDeclarations": tool_decls}]

        gc = {}
        if temperature is not None:
            gc["temperature"] = temperature
        if max_tokens is not None:
            gc["maxOutputTokens"] = max_tokens
        if thinking:
            gc["thinkingConfig"] = {"includeThoughts": True}

        if gc:
            body["generationConfig"] = gc

        return body

    def generate(
        self,
        prompt: str | list[Message],
        system: str | None = None,
        tools: list[ToolDef] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        thinking: bool = False,
        model: str = "",
    ) -> GenerationResult:
        """Unary generateContent."""
        if isinstance(prompt, str):
            messages = [Message(role="user", content=prompt)]
        else:
            messages = prompt

        api_model, auto_thinking = resolve_model(model or self.model)
        if not thinking:
            thinking = auto_thinking

        body = self._build_body(messages, system, tools, temperature, max_tokens, thinking)

        req = Request(
            self._url("generateContent", model=api_model),
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )

        try:
            with urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode())
        except HTTPError as e:
            error_body = e.read().decode()
            raise RuntimeError(f"Gemini API {e.code}: {error_body}") from e

        return self._parse_response(data, model=api_model)

    def stream(
        self,
        prompt: str | list[Message],
        system: str | None = None,
        tools: list[ToolDef] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        thinking: bool = False,
        model: str = "",
    ) -> Generator[GenerationResult, None, None]:
        """Server-sent events streaming."""
        if isinstance(prompt, str):
            messages = [Message(role="user", content=prompt)]
        else:
            messages = prompt

        api_model, auto_thinking = resolve_model(model or self.model)
        if not thinking:
            thinking = auto_thinking

        body = self._build_body(messages, system, tools, temperature, max_tokens, thinking)

        req = Request(
            self._url("streamGenerateContent", stream=True, model=api_model),
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )

        try:
            with urlopen(req, timeout=120) as resp:
                buffer = ""
                for raw in resp:
                    chunk = raw.decode("utf-8", errors="replace")
                    buffer += chunk
                    while "\n" in buffer:
                        line, buffer = buffer.split("\n", 1)
                        line = line.strip()
                        if not line or line.startswith(":"):
                            continue
                        if line.startswith("data: "):
                            json_str = line[6:]
                            if json_str == "[DONE]":
                                return
                            try:
                                data = json.loads(json_str)
                                yield self._parse_response(data, model=api_model)
                            except json.JSONDecodeError:
                                continue
        except HTTPError as e:
            error_body = e.read().decode()
            raise RuntimeError(f"Gemini API {e.code}: {error_body}") from e

    def list_models(self) -> list[dict]:
        """List available models."""
        req = Request(f"{self.base_url}/models?key={self.api_key}")
        try:
            with urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode())
            return data.get("models", [])
        except HTTPError:
            return []

    def _parse_response(self, data: dict, model: str = "") -> GenerationResult:
        result = GenerationResult(model=model or self.model)
        usage = data.get("usageMetadata", {})
        result.usage = {
            "prompt_tokens": usage.get("promptTokenCount", 0),
            "completion_tokens": usage.get("candidatesTokenCount", 0),
            "total_tokens": usage.get("totalTokenCount", 0),
        }

        for candidate in data.get("candidates", []):
            content = candidate.get("content", {})
            for part in content.get("parts", []):
                if part.get("thought"):
                    result.thoughts += part.get("text", "")
                elif "text" in part:
                    result.text += part["text"]
                if "functionCall" in part:
                    fc = part["functionCall"]
                    result.tool_calls.append(
                        ToolCall(
                            name=fc.get("name", ""),
                            args=json.dumps(fc.get("args", {})),
                            id=fc.get("id", f"call_{fc.get('name', '')}"),
                        )
                    )

            fr = candidate.get("finishReason", "STOP")
            reason_map = {
                "STOP": "stop",
                "MAX_TOKENS": "max_tokens",
                "SAFETY": "safety",
                "RECITATION": "recitation",
            }
            result.finish_reason = reason_map.get(fr, fr.lower())
            if fr != "STOP":
                break

        return result
