"""
android-claw CLI — VENOM∞ Android Claw SDK

Usage:
  claw auth apikey <KEY>   Set Google AI API key (permanent, recommended)
  claw auth login           OAuth callback flow
  claw auth device          OAuth device code flow
  claw auth status          Show auth status and backend info
  claw auth refresh         Force token refresh
  claw auth remove          Remove stored API key
  claw proxy                Start OpenAI-compatible proxy
  claw stream <prompt>      Stream from backend
  claw generate <prompt>    Generate from backend
  claw quota                Show AICode quota (gRPC only)
  claw scan                 System scan
  claw skills               List Android skills
  claw models               List available models
"""

import argparse
import json
import sys
import time


def cmd_auth_apikey(args, auth):
    """Set Google AI API key."""
    key = args.key
    if not key:
        # Interactive: read from stdin
        try:
            key = input("  Paste your Google AI API key: ").strip()
        except EOFError:
            print("  Error: no key provided", file=sys.stderr)
            sys.exit(1)

    if not key or len(key) < 10:
        print("  ❌ Invalid API key (too short)", file=sys.stderr)
        sys.exit(1)

    auth.set_api_key(key)
    print(f"  ✅ API key saved to {auth.config_file}")
    print(f"  ✅ Key: {key[:20]}...{key[-4:]}")
    print()
    print("  You can now run: claw proxy")
    print("  Get a key from: https://aistudio.google.com/apikey")


def cmd_auth_remove(args, auth):
    """Remove stored API key."""
    if auth.has_api_key():
        auth.remove_api_key()
        print("  ✅ API key removed")
    else:
        print("  No API key stored")


def cmd_auth_login(args, auth):
    """Studio-identical OAuth login — no Studio needed."""
    try:
        auth.login()
    except Exception as e:
        print(f"  ❌ Login failed: {e}", file=sys.stderr)
        sys.exit(1)


def cmd_auth_code(args, auth):
    """Exchange an existing auth callback URL for tokens."""
    url = args.url
    if not url:
        url = input("  Paste the full callback URL: ").strip()
    if not url:
        print("  Error: no URL provided", file=sys.stderr)
        sys.exit(1)
    try:
        auth.login_with_code(url)
    except Exception as e:
        print(f"  ❌ Code exchange failed: {e}", file=sys.stderr)
        sys.exit(1)


def cmd_auth_device(args, auth):
    """OAuth device code flow."""
    if not auth.client_id:
        print(
            "  Studio OAuth credentials not configured.\n"
            "  Run: claw config --client-id ID --client-secret SECRET\n"
            "  See: recon/REVERSE_ENGINEERING.md for extraction from aiplugin.jar\n"
            "  Or use: gcloud auth application-default login (no credentials needed)",
            file=sys.stderr,
        )
        sys.exit(1)
    try:
        token = auth.login_device_flow()
        print(f"\n  ✅ Token: {token[:60]}...")
        if auth._state.refresh_token:
            print(f"  ✅ Refresh token saved")
    except Exception as e:
        print(f"  ❌ Device flow failed: {e}", file=sys.stderr)
        sys.exit(1)


def cmd_auth_status(args, auth):
    """Show auth status and backend info."""
    info = auth.get_backend_info()

    print("\n  ═══ CLAW Auth Status ═══\n")
    print(f"  Config:     {auth.config_file}")
    print(f"  API key:    {'✅ ' + auth.api_key[:20] + '...' if info['api_key'] else '❌ not set'}")
    print(f"  Studio:     {'✅ connected (port 9999)' if info['studio'] else '❌ not running'}")
    print(f"  Refresh:    {'✅' if info['refresh_token'] else '❌'}")
    print(f"  Token:      {'✅ valid' if info['access_token'] else '❌'}")
    print(f"  gcloud:     {'✅ available' if info['gcloud'] else '❌ not found'}")
    print(f"  Primary:    {info['primary']}")

    if auth._state.access_token:
        age = time.time() - auth._state.obtained_at
        ttl = auth._state.expires_at - time.time()
        if auth._state.expires_at > 0:
            print(f"  Token age:  {age:.0f}s")
            print(f"  TTL:        {ttl:.0f}s")
            print(f"  Expired:    {auth._state.is_expired}")

    print()


def cmd_auth_refresh(args, auth):
    """Force token refresh."""
    with auth._lock:
        auth._try_load()
        auth._try_refresh()
        auth._try_adc()
    if auth.has_token():
        print(f"  ✅ Token refreshed: {auth.get_token()[:60]}...")
    else:
        print("  ❌ No token available", file=sys.stderr)
        sys.exit(1)


def cmd_proxy(args, auth):
    """Start the OpenAI-compatible proxy."""
    from .proxy import ClawProxy

    proxy = ClawProxy(port=args.port, auth=auth, host=args.host)
    proxy.start(blocking=True)


def cmd_stream(args, auth):
    """Stream response from best available backend."""
    prompt = " ".join(args.prompt) if args.prompt else sys.stdin.read()
    if not prompt.strip():
        print("Error: prompt required", file=sys.stderr)
        sys.exit(1)

    if auth.has_api_key():
        from .gemini_client import GeminiClient
        client = GeminiClient(api_key=auth.api_key)
        model = args.model or "gemini-2.5-flash"
        for chunk in client.stream(prompt, model=model, temperature=args.temperature):
            sys.stdout.write(chunk.text)
            sys.stdout.flush()
    else:
        from .grpc_client import AICodeClient
        try:
            token = auth.get_token()
        except RuntimeError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        with AICodeClient() as client:
            for chunk in client.stream(prompt, token=token, temperature=args.temperature):
                sys.stdout.write(chunk.text)
                sys.stdout.flush()
    print()


def cmd_generate(args, auth):
    """Generate response from best available backend."""
    prompt = " ".join(args.prompt) if args.prompt else sys.stdin.read()
    if not prompt.strip():
        print("Error: prompt required", file=sys.stderr)
        sys.exit(1)

    if auth.has_api_key():
        from .gemini_client import GeminiClient
        client = GeminiClient(api_key=auth.api_key)
        model = args.model or "gemini-2.5-flash"
        result = client.generate(prompt, model=model, temperature=args.temperature)
        if result.thoughts:
            print(f"[thinking] {result.thoughts}\n")
        print(result.text)
    else:
        from .grpc_client import AICodeClient
        try:
            token = auth.get_token()
        except RuntimeError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        with AICodeClient() as client:
            result = client.generate(prompt, token=token, temperature=args.temperature)
            print(result.text)


def cmd_complete(args, auth):
    """Code completion via AIDA."""
    from .aida_client import AIDAClient, CompletionRequest

    try:
        path = args.file
        content = open(path).read()
    except Exception as e:
        print(f"Error reading {path}: {e}", file=sys.stderr)
        sys.exit(1)

    try:
        token = auth.get_token()
    except RuntimeError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    req = CompletionRequest(
        file_path=path,
        file_content=content,
        cursor_line=args.line,
        cursor_column=args.column,
        language=args.language,
    )

    with AIDAClient() as client:
        result = client.complete_code(req, token=token)
        print(result.completion)


def cmd_quota(args, auth):
    """Show AICode quota (gRPC only)."""
    from .grpc_client import AICodeClient

    try:
        token = auth.get_token()
    except RuntimeError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    with AICodeClient() as client:
        q = client.quota(token=token)
        print(json.dumps(q, indent=2))


def cmd_models(args, auth):
    """List available models."""
    from .gemini_client import MODELS

    print("\n  ═══ Available Models ═══\n")

    if auth.has_api_key():
        print("  Gemini REST (API key):")
        for model_id, info in MODELS.items():
            tag = ""
            if info.get("reasoning"):
                tag = " 🧠"
            print(f"    {model_id}{tag}")
            print(f"      {info['display']} — {info['context_window'] // 1024}K ctx, {info['max_output'] // 1024}K out")
    else:
        print("    (set API key with: claw auth apikey)")

    if auth.has_token():
        print("\n  AICode gRPC (Studio token):")
        print("    gemini-3-flash-preview")
        print("    gemini-3-flash-preview-thinking")

    print()


def cmd_scan(args, auth):
    """Show system scan."""
    info = auth.get_backend_info()

    print("\n  ═══ ANDROID CLAW — System Scan ═══\n")
    print(f"  SDK version:    2.1.0")
    print(f"  Config:         {auth.config_file}")

    print("\n  ─── Auth ───\n")
    print(f"  API key:        {'✅ configured' if info['api_key'] else '❌ not set'}")
    print(f"  Studio agent:   {'✅ port 9999' if info['studio'] else '❌ not running'}")
    print(f"  Refresh token:  {'✅' if info['refresh_token'] else '❌'}")
    print(f"  Access token:   {'✅' if info['access_token'] else '❌'}")
    print(f"  gcloud ADC:     {'✅' if info['gcloud'] else '❌'}")
    print(f"  Primary:        {info['primary']}")

    print("\n  ─── Backends ───\n")
    print("  Gemini REST")
    print("    Host:    generativelanguage.googleapis.com")
    print("    Auth:    API key")
    print("    Models:  gemini-2.5-flash, gemini-2.5-pro, thinking variants")
    print()
    print("  AICode gRPC")
    print("    Host:    aicode.googleapis.com:443")
    print("    Auth:    OAuth (Studio bridge / refresh / gcloud)")
    print("    Methods: GenerateContent, StreamGenerateContent, BidiGenerateContent")

    print("\n  ─── Proxy ───\n")
    print(f"  Local:   http://127.0.0.1:8765/v1/")
    print(f"  Health:  http://127.0.0.1:8765/health")
    print(f"  Models:  http://127.0.0.1:8765/v1/models")


def cmd_config(args, auth):
    """Save Studio OAuth credentials to ~/.config/claw/studio_oauth.json."""
    if not args.client_id or not args.client_secret:
        print(
            "  Usage: claw config --client-id ID --client-secret SECRET\n"
            "  See recon/REVERSE_ENGINEERING.md for how to extract from aiplugin.jar",
            file=sys.stderr,
        )
        sys.exit(1)
    auth.save_studio_creds(args.client_id, args.client_secret)
    from .auth import STUDIO_OAUTH_FILE
    print(f"  Studio OAuth credentials saved to {STUDIO_OAUTH_FILE}")


def cmd_skills(args, auth):
    """List installed Android skills."""
    import os
    skills_dir = os.path.join(
        os.path.dirname(__file__), "..", "..", "skills", "installed"
    )
    if not os.path.isdir(skills_dir):
        print("  No skills installed")
        return

    print("\n  ═══ Installed Android Skills ═══\n")
    for name in sorted(os.listdir(skills_dir)):
        skill_md = os.path.join(skills_dir, name, "SKILL.md")
        desc = ""
        if os.path.isfile(skill_md):
            with open(skill_md) as f:
                for line in f:
                    if line.startswith("description:"):
                        desc = line.split(":", 1)[1].strip()
                        break
        print(f"  {name}")
        if desc:
            print(f"    {desc}")


def main():
    parser = argparse.ArgumentParser(
        prog="claw",
        description="ANDROID CLAW SDK — VENOM∞ native Android agent",
    )
    sub = parser.add_subparsers(dest="command")

    # auth
    auth_p = sub.add_parser("auth", help="Token management")
    auth_sub = auth_p.add_subparsers(dest="auth_command")

    apikey_p = auth_sub.add_parser("apikey", help="Set Google AI API key (recommended)")
    apikey_p.add_argument("key", nargs="?", help="API key string")

    auth_sub.add_parser("remove", help="Remove stored API key")
    login_p = auth_sub.add_parser("login", help="Google OAuth login (same as Studio, no Studio needed)")
    auth_sub.add_parser("device", help="OAuth device code flow (headless)")
    code_p = auth_sub.add_parser("code", help="Exchange an existing auth callback URL")
    code_p.add_argument("url", help="Full callback URL with ?code= parameter")
    auth_sub.add_parser("status", help="Show auth status")
    auth_sub.add_parser("refresh", help="Force token refresh")

    # proxy
    proxy_p = sub.add_parser("proxy", help="Start OpenAI-compatible proxy")
    proxy_p.add_argument("--port", type=int, default=8765)
    proxy_p.add_argument("--host", default="127.0.0.1")

    # stream
    stream_p = sub.add_parser("stream", help="Stream from backend")
    stream_p.add_argument("prompt", nargs="*", help="Prompt text")
    stream_p.add_argument("--temperature", type=float, default=None)
    stream_p.add_argument("--model", default=None)

    # generate
    gen_p = sub.add_parser("generate", help="Generate from backend")
    gen_p.add_argument("prompt", nargs="*", help="Prompt text")
    gen_p.add_argument("--temperature", type=float, default=None)
    gen_p.add_argument("--model", default=None)

    # models
    sub.add_parser("models", help="List available models")

    # complete
    comp_p = sub.add_parser("complete", help="Code completion via AIDA")
    comp_p.add_argument("file", help="File path")
    comp_p.add_argument("--line", type=int, default=0)
    comp_p.add_argument("--column", type=int, default=0)
    comp_p.add_argument("--language", default="kotlin")

    # quota
    sub.add_parser("quota", help="Show AICode quota (gRPC only)")

    # scan
    sub.add_parser("scan", help="System scan")

    # config
    config_p = sub.add_parser("config", help="Configure Studio OAuth credentials")
    config_p.add_argument("--client-id", dest="client_id", help="OAuth client ID")
    config_p.add_argument("--client-secret", dest="client_secret", help="OAuth client secret")

    # skills
    sub.add_parser("skills", help="List Android skills")

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(0)

    from .auth import AuthManager
    auth = AuthManager()

    dispatch = {
        "auth": {
            "apikey": cmd_auth_apikey,
            "login": cmd_auth_login,
            "device": cmd_auth_device,
            "code": cmd_auth_code,
            "status": cmd_auth_status,
            "refresh": cmd_auth_refresh,
            "remove": cmd_auth_remove,
        },
        "proxy": cmd_proxy,
        "stream": cmd_stream,
        "generate": cmd_generate,
        "models": cmd_models,
        "complete": cmd_complete,
        "quota": cmd_quota,
        "scan": cmd_scan,
        "config": cmd_config,
        "skills": cmd_skills,
    }

    if args.command == "auth":
        if not args.auth_command:
            auth_p.print_help()
            sys.exit(0)
        handler = dispatch["auth"].get(args.auth_command)
    else:
        handler = dispatch.get(args.command)

    if handler:
        handler(args, auth)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
