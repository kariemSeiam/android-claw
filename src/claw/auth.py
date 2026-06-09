"""
Google auth management for Claw SDK.

Auth priority (checked in order):
  1. API key (generativelanguage.googleapis.com) — permanent, no refresh needed
  2. Studio agent bridge (port 9999) — 1P token with aicode/aida scopes
  3. Refresh token file — auto-refresh forever
  4. Cached access token file
  5. gcloud ADC (application-default login)

Config stored in: ~/.config/claw/config.json
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from typing import Optional

import requests

# ── Paths ──────────────────────────────────────────────────────

CLAW_CONFIG_DIR = Path.home() / ".config" / "claw"
CLAW_CONFIG_FILE = CLAW_CONFIG_DIR / "config.json"
DEFAULT_TOKEN_FILE = CLAW_CONFIG_DIR / "access_token.txt"
DEFAULT_REFRESH_FILE = CLAW_CONFIG_DIR / "refresh_token.json"
STUDIO_AGENT_URL = "http://127.0.0.1:9999/token"
TOKEN_LIFETIME_SECONDS = 3500  # Refresh 100s before 1h expiry
REFRESH_SAFETY_MARGIN = 300

# ── Studio OAuth credential config ─────────────────────────────
# Credentials are NOT stored in source. They are loaded at runtime from:
#   1. Environment variables: STUDIO_CLIENT_ID, STUDIO_CLIENT_SECRET
#   2. ~/.config/claw/studio_oauth.json  {"client_id": "...", "client_secret": "..."}
#   3. Empty strings (Studio OAuth flows will fail with a clear message)
#
# To configure: run `claw config --client-id ID --client-secret SECRET`
# The credentials are "installed app" credentials embedded in Android Studio.
# See recon/REVERSE_ENGINEERING.md for how to extract them from aiplugin.jar.

STUDIO_OAUTH_FILE = CLAW_CONFIG_DIR / "studio_oauth.json"


def _load_studio_creds() -> tuple[str, str]:
    """Return (client_id, client_secret) from env or config file. Empty strings if not set."""
    client_id = os.environ.get("STUDIO_CLIENT_ID", "")
    client_secret = os.environ.get("STUDIO_CLIENT_SECRET", "")
    if client_id and client_secret:
        return client_id, client_secret
    if STUDIO_OAUTH_FILE.exists():
        try:
            data = json.loads(STUDIO_OAUTH_FILE.read_text())
            return data.get("client_id", ""), data.get("client_secret", "")
        except (json.JSONDecodeError, OSError):
            pass
    return "", ""


# Scopes Studio requests (from GoogleLoginService1pImpl)
STUDIO_SCOPES = [
    "email",
    "openid",
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/userinfo.email",
]


# ── Data ───────────────────────────────────────────────────────

@dataclass
class TokenState:
    access_token: str = ""
    refresh_token: str = ""
    client_id: str = ""
    client_secret: str = ""
    token_uri: str = "https://oauth2.googleapis.com/token"
    obtained_at: float = 0.0
    expires_at: float = 0.0

    @property
    def is_expired(self) -> bool:
        if not self.access_token:
            return True
        if self.expires_at == 0:
            return True
        return time.time() > (self.expires_at - REFRESH_SAFETY_MARGIN)

    @property
    def is_valid(self) -> bool:
        return bool(self.access_token) and not self.is_expired


# ── Auth Manager ───────────────────────────────────────────────

class AuthManager:
    """Manages Google auth with automatic refresh."""

    def __init__(
        self,
        config_file: str = str(CLAW_CONFIG_FILE),
        token_file: str = str(DEFAULT_TOKEN_FILE),
        refresh_file: str = str(DEFAULT_REFRESH_FILE),
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        scopes: Optional[list[str]] = None,
    ):
        self.config_file = Path(config_file)
        self.token_file = Path(token_file)
        self.refresh_file = Path(refresh_file)
        _default_id, _default_secret = _load_studio_creds()
        self.client_id = client_id or _default_id
        self.client_secret = client_secret or _default_secret
        self.api_key: str = ""
        self.scopes = scopes or STUDIO_SCOPES
        self._state = TokenState()
        self._lock = threading.Lock()
        self._refresh_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

        CLAW_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        self._load_config()

    def save_studio_creds(self, client_id: str, client_secret: str) -> None:
        """Persist Studio OAuth credentials to ~/.config/claw/studio_oauth.json."""
        STUDIO_OAUTH_FILE.write_text(
            json.dumps({"client_id": client_id, "client_secret": client_secret}, indent=2)
        )
        self.client_id = client_id
        self.client_secret = client_secret

    # ── Config persistence ─────────────────────────────────────

    def _load_config(self):
        if self.config_file.exists():
            try:
                data = json.loads(self.config_file.read_text())
                self.api_key = data.get("api_key", "")
            except (json.JSONDecodeError, OSError):
                pass

    def _save_config(self):
        data = {"api_key": self.api_key}
        self.config_file.write_text(json.dumps(data, indent=2))

    # ── Public API ─────────────────────────────────────────────

    def has_api_key(self) -> bool:
        return bool(self.api_key and len(self.api_key) > 10)

    def get_token(self) -> str:
        """Get a valid OAuth access token, refreshing if needed.

        Priority:
          1. Studio agent (1P token with aicode/aida scopes)
          2. Current in-memory token
          3. Refresh token from disk
          4. gcloud ADC
        """
        with self._lock:
            # 1. Studio agent
            token = self._try_studio_agent()
            if token:
                self._state.access_token = token
                self._state.obtained_at = time.time()
                self._state.expires_at = time.time() + TOKEN_LIFETIME_SECONDS
                self._persist_token()
                return token

            # 2. In-memory token
            if self._state.is_valid:
                return self._state.access_token

            # 3. Load from disk and try refresh
            self._try_load()
            if self._state.is_valid:
                return self._state.access_token

            # 4. gcloud ADC
            self._try_adc()
            if self._state.is_valid:
                return self._state.access_token

        raise RuntimeError(
            "No valid token. Options:\n"
            "  1. Set API key: claw auth apikey\n"
            "  2. Run: claw auth login\n"
            "  3. Start Android Studio with Claw plugin\n"
            "  4. Run: gcloud auth application-default login"
        )

    def has_token(self) -> bool:
        try:
            return bool(self.get_token())
        except RuntimeError:
            return False

    def set_api_key(self, key: str):
        self.api_key = key.strip()
        self._save_config()

    def remove_api_key(self):
        self.api_key = ""
        self._save_config()

    def get_backend_info(self) -> dict:
        info = {
            "api_key": self.has_api_key(),
            "studio": False,
            "refresh_token": bool(self._state.refresh_token),
            "access_token": False,
            "gcloud": False,
            "config_dir": str(CLAW_CONFIG_DIR),
        }

        # Check Studio
        try:
            req = urllib.request.Request(STUDIO_AGENT_URL, method="GET")
            with urllib.request.urlopen(req, timeout=2) as resp:
                token = resp.read().decode().strip()
                studio_ok = len(token) > 20 and not token.startswith("{")
                info["studio"] = studio_ok
                if studio_ok:
                    info["access_token"] = True
        except Exception:
            pass

        # Check persisted token file
        if not info["access_token"] and self.token_file.exists():
            try:
                t = self.token_file.read_text().strip()
                if len(t) > 20:
                    info["access_token"] = True
            except OSError:
                pass

        # Check gcloud
        info["gcloud"] = __import__("shutil").which("gcloud") is not None

        # Primary
        if info["api_key"]:
            info["primary"] = "api_key"
        elif info["studio"]:
            info["primary"] = "studio"
        elif info["refresh_token"]:
            info["primary"] = "refresh_token"
        elif info["access_token"]:
            info["primary"] = "access_token"
        elif info["gcloud"]:
            info["primary"] = "gcloud"
        else:
            info["primary"] = "none"

        return info

    def start_refresh_daemon(self, interval: int = 60):
        if self._refresh_thread and self._refresh_thread.is_alive():
            return
        self._stop_event.clear()
        self._refresh_thread = threading.Thread(
            target=self._refresh_loop, daemon=True, args=(interval,)
        )
        self._refresh_thread.start()

    def stop_refresh_daemon(self):
        self._stop_event.set()
        if self._refresh_thread:
            self._refresh_thread.join(timeout=5)

    # ── Auth flows ─────────────────────────────────────────────

    def login(self, port: int = 0) -> str:
        """Studio-identical OAuth login. Opens browser, captures callback.

        Uses the EXACT same client_id, client_secret, and scopes as
        Android Studio's Gemini plugin. The resulting tokens are
        identical to what Studio gets — no Studio needed.

        Args:
            port: Local port for callback (0 = auto-select)

        Returns:
            Access token string
        """
        if not self.client_id or not self.client_secret:
            raise ValueError("No OAuth credentials configured")

        # Bind to find an available port
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port or 0))
        actual_port = sock.getsockname()[1]
        sock.close()

        redirect_uri = f"http://localhost:{actual_port}"
        auth_url = (
            "https://accounts.google.com/o/oauth2/auth?"
            + urllib.parse.urlencode({
                "client_id": self.client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": " ".join(self.scopes),
                "access_type": "offline",
                "prompt": "consent",
            })
        )

        code_holder: list[str] = []
        error_holder: list[str] = []

        class CallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                qs = urllib.parse.parse_qs(
                    urllib.parse.urlparse(self.path).query
                )
                if "code" in qs:
                    code_holder.append(qs["code"][0])
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write(
                        b"<html><body style='font-family:monospace;padding:40px'>"
                        b"<h1>&#10004; Claw authenticated</h1>"
                        b"<p>You can close this window.</p>"
                        b"</body></html>"
                    )
                    threading.Thread(target=self.server.shutdown).start()
                elif "error" in qs:
                    error_holder.append(qs["error"][0])
                    self.send_response(400)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write(
                        f"<h1>Error: {qs['error'][0]}</h1>".encode()
                    )
                    threading.Thread(target=self.server.shutdown).start()
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, *a):
                pass

        # Print URL for the user
        print()
        print("  ═══ CLAW OAuth Login ═══")
        print()
        print(f"  Opening browser...")
        print(f"  Callback: http://localhost:{actual_port}")
        print()

        try:
            webbrowser.open(auth_url)
        except Exception:
            print(f"  Open manually: {auth_url}")
            print()

        # Wait for callback
        server = HTTPServer(("127.0.0.1", actual_port), CallbackHandler)
        server.timeout = 180
        try:
            server.handle_request()
            server.server_close()
        except Exception:
            pass

        if error_holder:
            raise RuntimeError(f"OAuth error: {error_holder[0]}")

        if not code_holder:
            raise RuntimeError(
                "No auth code received (timed out).\n"
                "  Make sure you completed the Google login in your browser."
            )

        auth_code = code_holder[0]
        print(f"  Auth code received, exchanging for tokens...")

        # Exchange code for tokens
        resp = requests.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": auth_code,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
            timeout=15,
        )
        d = resp.json()

        if "access_token" not in d:
            raise RuntimeError(f"Token exchange failed: {json.dumps(d, indent=2)}")

        self._apply_token_response(d)
        self._persist_token()

        # Save refresh token if we got one
        if self._state.refresh_token:
            self._save_refresh_token()

        print(f"  ✅ Access token: {self._state.access_token[:40]}...")
        if self._state.refresh_token:
            print(f"  ✅ Refresh token saved to {self.refresh_file}")
        else:
            print(f"  ⚠ No refresh token (access_type=offline may have been ignored)")
        print()

        return self._state.access_token

    def login_with_code(self, callback_url: str) -> str:
        """Exchange an auth code from an existing callback URL.

        For when you already have a URL like:
          http://localhost:35475/?code=4/0AeoWu...&scope=...

        Just paste the full URL and claw handles the rest.
        """
        parsed = urllib.parse.urlparse(callback_url)
        qs = urllib.parse.parse_qs(parsed.query)

        if "code" not in qs:
            raise ValueError("No 'code' parameter found in URL")

        auth_code = qs["code"][0]

        # We need a redirect_uri that matches — use the host from the URL
        redirect_uri = f"{parsed.scheme}://{parsed.netloc}"

        print(f"  Exchanging auth code...")

        resp = requests.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": auth_code,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
            timeout=15,
        )
        d = resp.json()

        if "access_token" not in d:
            raise RuntimeError(f"Token exchange failed: {json.dumps(d, indent=2)}")

        self._apply_token_response(d)
        self._persist_token()

        if self._state.refresh_token:
            self._save_refresh_token()

        print(f"  ✅ Access token: {self._state.access_token[:40]}...")
        if self._state.refresh_token:
            print(f"  ✅ Refresh token saved to {self.refresh_file}")
        print()

        return self._state.access_token

    def login_device_flow(self) -> str:
        """OAuth2 device code flow — for headless environments."""
        if not self.client_id or not self.client_secret:
            raise ValueError("No OAuth credentials configured")

        resp = requests.post(
            "https://oauth2.googleapis.com/device/code",
            data={
                "client_id": self.client_id,
                "scope": " ".join(self.scopes),
            },
            timeout=15,
        )
        resp.raise_for_status()
        d = resp.json()
        device_code = d["device_code"]
        user_code = d["user_code"]
        verification_url = d.get("verification_url", d.get("verification_uri", ""))

        print(f"\n  Visit: {verification_url}")
        print(f"  Code:  {user_code}\n")
        print("  Waiting for authorization...")

        deadline = time.time() + 300
        while time.time() < deadline:
            time.sleep(5)
            resp = requests.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "device_code": device_code,
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                },
                timeout=15,
            )
            d = resp.json()
            if "access_token" in d:
                self._apply_token_response(d)
                self._persist_token()
                if self._state.refresh_token:
                    self._save_refresh_token()
                return self._state.access_token
            if d.get("error") == "authorization_pending":
                print("  ...", end="", flush=True)
                continue
            if d.get("error") == "slow_down":
                time.sleep(5)
                continue
            raise RuntimeError(f"Device flow failed: {d.get('error', d)}")

        raise RuntimeError("Device flow timed out (5 min)")

    # ── Internal ───────────────────────────────────────────────

    def _try_studio_agent(self) -> str | None:
        """Try to get 1P token from Studio's Claw agent on port 9999."""
        try:
            req = urllib.request.Request(STUDIO_AGENT_URL, method="GET")
            with urllib.request.urlopen(req, timeout=3) as resp:
                token = resp.read().decode().strip()
                if token and len(token) > 20 and not token.startswith("{"):
                    return token
        except Exception:
            pass
        return None

    def _try_load(self):
        """Load refresh token from file and try to get a fresh access token."""
        if self.refresh_file.exists():
            try:
                data = json.loads(self.refresh_file.read_text())
                self._state.refresh_token = data.get("refresh_token", "")
                self._state.client_id = data.get("client_id", self.client_id)
                self._state.client_secret = data.get("client_secret", self.client_secret)
                self._state.token_uri = data.get("token_uri", "https://oauth2.googleapis.com/token")
                if self._state.refresh_token:
                    self._try_refresh()
                    return
            except (json.JSONDecodeError, KeyError, OSError):
                pass

        # Fallback: raw access token from file
        if self.token_file.exists():
            try:
                token = self.token_file.read_text().strip()
                if token and len(token) > 20:
                    self._state.access_token = token
                    self._state.obtained_at = time.time()
                    self._state.expires_at = time.time() + TOKEN_LIFETIME_SECONDS
            except OSError:
                pass

    def _try_refresh(self):
        """Use refresh_token to get a new access_token."""
        if not self._state.refresh_token or not self._state.client_id:
            return

        try:
            resp = requests.post(
                self._state.token_uri,
                data={
                    "client_id": self._state.client_id,
                    "client_secret": self._state.client_secret,
                    "refresh_token": self._state.refresh_token,
                    "grant_type": "refresh_token",
                },
                timeout=15,
            )
            d = resp.json()
            if "access_token" in d:
                self._apply_token_response(d)
                self._persist_token()
        except Exception:
            pass

    def _try_adc(self):
        """Try gcloud application-default credentials."""
        try:
            result = subprocess.run(
                ["gcloud", "auth", "application-default", "print-access-token"],
                capture_output=True, text=True, timeout=10,
            )
            if result.returncode == 0 and result.stdout.strip():
                self._state.access_token = result.stdout.strip()
                self._state.obtained_at = time.time()
                self._state.expires_at = time.time() + TOKEN_LIFETIME_SECONDS
                self._persist_token()
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass

    def _apply_token_response(self, d: dict):
        self._state.access_token = d.get("access_token", "")
        expires_in = d.get("expires_in", TOKEN_LIFETIME_SECONDS)
        self._state.obtained_at = time.time()
        self._state.expires_at = time.time() + int(expires_in)
        if "refresh_token" in d:
            self._state.refresh_token = d["refresh_token"]

    def _persist_token(self):
        if self._state.access_token:
            self.token_file.parent.mkdir(parents=True, exist_ok=True)
            self.token_file.write_text(self._state.access_token)

    def _save_refresh_token(self):
        """Save refresh token for permanent auto-refresh."""
        data = {
            "refresh_token": self._state.refresh_token,
            "client_id": self._state.client_id,
            "client_secret": self._state.client_secret,
            "token_uri": self._state.token_uri,
            "scopes": self.scopes,
            "saved_at": time.time(),
        }
        self.refresh_file.parent.mkdir(parents=True, exist_ok=True)
        self.refresh_file.write_text(json.dumps(data, indent=2))

    def _refresh_loop(self, interval: int):
        while not self._stop_event.wait(interval):
            with self._lock:
                if self._state.is_expired:
                    self._try_refresh()
                    if not self._state.is_valid:
                        self._try_adc()
