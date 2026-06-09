"""
AICode gRPC client — talks to Android Studio's Gemini backend.

Uses the same proto as the Gemini plugin:
  google.gca.aicode.v1beta.PredictionService
  Endpoint: aicode.googleapis.com:443
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Generator, Optional

import grpc

# Proto path resolution: installed package vs dev mode
_PROTO_DIR = Path(__file__).parent.parent.parent / "proto"
if _PROTO_DIR.exists():
    sys.path.insert(0, str(_PROTO_DIR))

import aicode_pb2
import aicode_pb2_grpc


AICODE_HOST = "aicode.googleapis.com:443"
DEFAULT_MODEL = "gemini-3-flash-preview"


@dataclass
class Message:
    role: str  # "user", "assistant", "system"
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
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = "stop"
    usage: dict = field(default_factory=dict)
    grounding_sources: list[str] = field(default_factory=list)


class AICodeClient:
    """gRPC client for AICode PredictionService."""

    def __init__(
        self,
        host: str = AICODE_HOST,
        experience: str = "chat_agent_mode",
    ):
        self.host = host
        self.experience = experience
        self._channel: Optional[grpc.Channel] = None
        self._stub: Optional[aicode_pb2_grpc.PredictionServiceStub] = None

    def _ensure_channel(self):
        if self._channel is None:
            self._channel = grpc.secure_channel(
                self.host, grpc.ssl_channel_credentials()
            )
            self._stub = aicode_pb2_grpc.PredictionServiceStub(self._channel)

    def _build_request(
        self,
        messages: list[Message],
        system: str | None = None,
        tools: list[ToolDef] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        google_search: bool = False,
    ) -> aicode_pb2.GenerateContentRequest:
        req = aicode_pb2.GenerateContentRequest()
        req.aicode.experience = self.experience

        # System instruction
        if system:
            req.system_instruction.role = "user"
            req.system_instruction.parts.add().text = system

        # Messages → Contents
        for msg in messages:
            content = req.contents.add()
            content.role = msg.role
            content.parts.add().text = str(msg.content) if msg.content else ""

        # Function declarations
        if tools:
            tool = req.tools.add()
            for td in tools:
                fd = tool.function_declarations.add()
                fd.name = td.name
                fd.description = td.description
                if td.parameters:
                    fd.parameters.CopyFrom(json_to_schema(td.parameters))

        # GoogleSearch grounding — separate tool entry; presence alone enables it
        if google_search:
            gs_tool = req.tools.add()
            gs_tool.google_search.CopyFrom(aicode_pb2.GoogleSearch())

        # Generation config
        if temperature is not None or max_tokens is not None:
            cfg = req.generation_config
            if temperature is not None:
                cfg.temperature = temperature
            if max_tokens is not None:
                cfg.max_output_tokens = max_tokens

        return req

    def _metadata(self, token: str) -> list[tuple[str, str]]:
        return [("authorization", f"Bearer {token}")]

    def generate(
        self,
        prompt: str | list[Message],
        system: str | None = None,
        token: str = "",
        tools: list[ToolDef] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: int | None = 60,
        google_search: bool = False,
    ) -> GenerationResult:
        """Unary GenerateContent."""
        self._ensure_channel()
        if isinstance(prompt, str):
            messages = [Message(role="user", content=prompt)]
        else:
            messages = prompt

        req = self._build_request(
            messages, system, tools, temperature, max_tokens, google_search
        )
        resp = self._stub.GenerateContent(
            req, metadata=self._metadata(token), timeout=timeout
        )
        return self._parse_response(resp)

    def stream(
        self,
        prompt: str | list[Message],
        system: str | None = None,
        token: str = "",
        tools: list[ToolDef] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Generator[GenerationResult, None, None]:
        """Server-streaming GenerateContent."""
        self._ensure_channel()
        if isinstance(prompt, str):
            messages = [Message(role="user", content=prompt)]
        else:
            messages = prompt

        req = self._build_request(messages, system, tools, temperature, max_tokens)
        for resp in self._stub.StreamGenerateContent(
            req, metadata=self._metadata(token)
        ):
            yield self._parse_response(resp)

    def quota(self, token: str = "", timeout: int | None = 15) -> dict:
        """Fetch quota status."""
        self._ensure_channel()
        req = aicode_pb2.FetchQuotaStatusRequest()
        resp = self._stub.FetchQuotaStatus(
            req, metadata=self._metadata(token), timeout=timeout
        )
        buckets = []
        for b in resp.bucket_info:
            buckets.append(
                {
                    "tier": b.tier,
                    "requests_remaining": b.requests_remaining,
                    "input_tokens_remaining": b.input_tokens_remaining,
                    "output_tokens_remaining": b.output_tokens_remaining,
                }
            )
        return {"buckets": buckets}

    def _parse_response(self, resp: aicode_pb2.GenerateContentResponse) -> GenerationResult:
        result = GenerationResult()
        usage = {}
        if resp.usage_metadata:
            usage = {
                "prompt_tokens": resp.usage_metadata.prompt_token_count,
                "completion_tokens": resp.usage_metadata.candidates_token_count,
                "total_tokens": resp.usage_metadata.total_token_count,
            }
        result.usage = usage

        for candidate in resp.candidates:
            for part in candidate.content.parts:
                if part.text:
                    result.text += part.text
                if part.HasField("function_call"):
                    result.tool_calls.append(
                        ToolCall(
                            name=part.function_call.name,
                            args=part.function_call.args,
                            id=part.function_call.id,
                        )
                    )

            # Extract GoogleSearch grounding sources
            gm = candidate.grounding_metadata
            seen_uris: set[str] = set()
            for chunk in gm.grounding_chunks:
                uri = chunk.web.uri
                if uri and uri not in seen_uris:
                    seen_uris.add(uri)
                    title = chunk.web.title or uri
                    result.grounding_sources.append(f"{title} — {uri}")

            if candidate.finish_reason > 0:
                reason_map = {
                    1: "stop",
                    2: "max_tokens",
                    3: "safety",
                    4: "recitation",
                    5: "other",
                }
                result.finish_reason = reason_map.get(
                    candidate.finish_reason, f"unknown({candidate.finish_reason})"
                )
                break

        return result

    def close(self):
        if self._channel:
            self._channel.close()
            self._channel = None
            self._stub = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def json_to_schema(obj: dict) -> aicode_pb2.Schema:
    """Convert a JSON Schema dict to a protobuf Schema."""
    s = aicode_pb2.Schema()
    type_map = {
        "string": 1, "number": 2, "integer": 3, "boolean": 4,
        "array": 5, "object": 6, "null": 7,
    }
    s.type = type_map.get(obj.get("type", "string"), 1)
    if "description" in obj:
        s.description = obj["description"]
    if "title" in obj:
        s.title = obj["title"]
    if "properties" in obj:
        for key, val in obj["properties"].items():
            s.properties[key].CopyFrom(json_to_schema(val))
    if "required" in obj:
        s.required.extend(obj["required"])
    if "items" in obj:
        s.items.append(json_to_schema(obj["items"]))
    return s
