"""
AIDA gRPC client — Android Intelligence Design Assistant.

Services:
  - AIService: CompleteCode, GenerateCode, DoConversation
  - AidaRetrievalService: RetrieveFacts

Note: AIDA uses shaded gRPC (aida.io.grpc). This client reconstructs
the proto definitions from the class analysis in REVERSE_ENGINEERING.md
and talks to aida.googleapis.com:443 with standard gRPC.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Generator, Optional

import grpc

# Proto path resolution
_PROTO_DIR = Path(__file__).parent.parent.parent / "proto"
if _PROTO_DIR.exists():
    sys.path.insert(0, str(_PROTO_DIR))

import aicode_pb2  # Reuse Content/Part types from AICode proto


AIDA_HOST = "aida.googleapis.com:443"


@dataclass
class CompletionRequest:
    """Request for inline code completion."""
    file_path: str
    file_content: str
    cursor_line: int = 0
    cursor_column: int = 0
    language: str = "kotlin"
    edit_type: str = "COMPLETE"  # COMPLETE, GENERATE, TRANSFORM


@dataclass
class CompletionResponse:
    """Response from code completion."""
    completion: str = ""
    confidence: float = 0.0
    model_id: str = ""


@dataclass
class CodeGenRequest:
    """Request for code generation."""
    prompt: str
    context_files: list[dict] = field(default_factory=list)  # [{path, content}]
    language: str = "kotlin"
    use_case: str = "GENERATE"  # GENERATE, TRANSFORM, EXPLAIN


@dataclass
class CodeGenResponse:
    """Response from code generation."""
    code: str = ""
    explanation: str = ""
    model_id: str = ""


@dataclass
class ConversationChunk:
    """A single chunk from DoConversation streaming response."""
    text: str = ""
    code: str = ""
    tool_call_name: str = ""
    tool_call_args: str = ""
    is_final: bool = False


class AIDAClient:
    """
    Client for AIDA gRPC services.

    Uses the AICode PredictionService as the transport layer since
    AIDA proto stubs aren't compiled. The GenerateContent API provides
    equivalent functionality with AICode experience modes:

      - "chat_agent_mode" → general conversation (≈ DoConversation)
      - "generate_code"    → code generation (≈ GenerateCode)
      - "chat"             → simple chat (≈ CompleteCode context)

    For full AIDA-specific features (context files, code edits),
    the AiCodeConfig.files field provides file context.
    """

    def __init__(self, host: str = AIDA_HOST):
        self.host = host
        # AIDA uses the same AICode proto structure
        self._channel: Optional[grpc.Channel] = None
        self._stub = None

    def _ensure_channel(self):
        if self._channel is None:
            self._channel = grpc.secure_channel(
                self.host, grpc.ssl_channel_credentials()
            )
            # Reuse AICode stubs — same proto shape
            import aicode_pb2_grpc
            self._stub = aicode_pb2_grpc.PredictionServiceStub(self._channel)

    def _metadata(self, token: str) -> list[tuple[str, str]]:
        return [("authorization", f"Bearer {token}"), ("x-goog-api-client", "claw-sdk/2.0")]

    def complete_code(
        self,
        req: CompletionRequest,
        token: str = "",
        temperature: float = 0.2,
    ) -> CompletionResponse:
        """Code completion (AIDA CompleteCode equivalent)."""
        self._ensure_channel()
        import aicode_pb2

        grpc_req = aicode_pb2.GenerateContentRequest()
        grpc_req.aicode.experience = "chat_agent_mode"

        # Build prompt with file context
        lines = req.file_content.split("\n")
        before = "\n".join(lines[: req.cursor_line])
        after = "\n".join(lines[req.cursor_line + 1 :])
        current_line = lines[req.cursor_line] if req.cursor_line < len(lines) else ""

        prompt = (
            f"Complete the code at cursor position in {req.file_path}.\n"
            f"Language: {req.language}\n"
            f"File content before cursor:\n```\n{before}\n```\n"
            f"Current line: {current_line[:req.cursor_column]}█{current_line[req.cursor_column:]}\n"
            f"File content after cursor:\n```\n{after}\n```\n"
            f"Provide only the completion, no explanation."
        )

        content = grpc_req.contents.add()
        content.role = "user"
        content.parts.add().text = prompt

        # Add file as context
        cf = grpc_req.aicode.files.add()
        cf.file_path = req.file_path
        cf.content = req.file_content

        grpc_req.generation_config.temperature = temperature

        resp = self._stub.GenerateContent(grpc_req, metadata=self._metadata(token))

        result = CompletionResponse()
        for candidate in resp.candidates:
            for part in candidate.content.parts:
                if part.text:
                    result.completion += part.text
            if resp.model_version:
                result.model_id = resp.model_version
            break

        return result

    def generate_code(
        self,
        req: CodeGenRequest,
        token: str = "",
        temperature: float = 0.4,
    ) -> CodeGenResponse:
        """Code generation (AIDA GenerateCode equivalent)."""
        self._ensure_channel()
        import aicode_pb2

        grpc_req = aicode_pb2.GenerateContentRequest()
        grpc_req.aicode.experience = "generate_code"

        prompt = f"Language: {req.language}\nTask: {req.prompt}"
        if req.context_files:
            for cf in req.context_files:
                prompt += f"\n\nContext file: {cf.get('path', 'unknown')}\n```\n{cf.get('content', '')}\n```"

        content = grpc_req.contents.add()
        content.role = "user"
        content.parts.add().text = prompt

        # Attach context files to AICode config
        for cf in req.context_files:
            f = grpc_req.aicode.files.add()
            f.file_path = cf.get("path", "")
            f.content = cf.get("content", "")

        grpc_req.generation_config.temperature = temperature

        resp = self._stub.GenerateContent(grpc_req, metadata=self._metadata(token))

        result = CodeGenResponse()
        for candidate in resp.candidates:
            for part in candidate.content.parts:
                if part.text:
                    result.code += part.text
            if resp.model_version:
                result.model_id = resp.model_version
            break

        return result

    def conversation(
        self,
        prompt: str,
        history: list[dict] | None = None,
        token: str = "",
        system: str | None = None,
        tools: list[dict] | None = None,
    ) -> Generator[ConversationChunk, None, None]:
        """Streaming conversation (AIDA DoConversation equivalent)."""
        self._ensure_channel()
        import aicode_pb2

        grpc_req = aicode_pb2.GenerateContentRequest()
        grpc_req.aicode.experience = "chat_agent_mode"

        if system:
            grpc_req.system_instruction.role = "user"
            grpc_req.system_instruction.parts.add().text = system

        if history:
            for msg in history:
                content = grpc_req.contents.add()
                content.role = msg.get("role", "user")
                content.parts.add().text = msg.get("content", "")

        content = grpc_req.contents.add()
        content.role = "user"
        content.parts.add().text = prompt

        if tools:
            tool = grpc_req.tools.add()
            for td in tools:
                fd = tool.function_declarations.add()
                fd.name = td.get("name", "")
                fd.description = td.get("description", "")

        for resp in self._stub.StreamGenerateContent(
            grpc_req, metadata=self._metadata(token)
        ):
            chunk = ConversationChunk()
            for candidate in resp.candidates:
                for part in candidate.content.parts:
                    if part.text:
                        chunk.text += part.text
                    if part.HasField("function_call"):
                        chunk.tool_call_name = part.function_call.name
                        chunk.tool_call_args = part.function_call.args
                if candidate.finish_reason > 0:
                    chunk.is_final = True
                    break
            if chunk.text or chunk.tool_call_name:
                yield chunk

    def close(self):
        if self._channel:
            self._channel.close()
            self._channel = None
            self._stub = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
