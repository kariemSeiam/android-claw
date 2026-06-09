"""
ANDROID CLAW SDK v2.1 — standalone, no Studio required.

Provides:
  - Google AI API key auth (primary — permanent, zero refresh)
  - OAuth2 token management with auto-refresh (fallback)
  - Gemini REST client (generativelanguage.googleapis.com)
  - AICode gRPC client (aicode.googleapis.com — Studio token)
  - AIDA gRPC client (code completion)
  - OpenAI-compatible HTTP proxy (dual backend)
  - CLI entry point

Config: ~/.config/claw/config.json
"""

__version__ = "2.1.0"
