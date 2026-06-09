"""
android-claw MCP server — Claude's Android AI expert.

Tools:
  claw_ask              Ask Gemini anything via Studio auth
  claw_ask_skill        Ask with an official Google Android skill as context
  claw_ask_docs         Ask with live GoogleSearch grounding (developer.android.com)
  claw_complete         AIDA code completion for a Kotlin/Java file
  claw_list_skills      List available Android skills (both sources)
  claw_get_skill        Get full content of a skill by name
  claw_search_skills    Search skills by keyword
  claw_quota            Check AICode quota
  claw_devices          List connected Android devices
  claw_logcat           Read device logcat output
  claw_screenshot       Capture screenshot from device
  claw_shell            Run adb shell command (runs with device shell privileges)
  claw_ui_hierarchy     Dump UI hierarchy from device
  claw_install          Install APK to device
  claw_maven_version    Get latest Maven library version
  claw_dependency_check Check all Gradle deps for updates via Maven Central

Auth: Studio agent on port 9999 (requires Android Studio running).
"""

from __future__ import annotations

import base64
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import urllib.parse
import urllib.request
import urllib.error
from pathlib import Path

SDK_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(SDK_ROOT / "src"))

from mcp.server.fastmcp import FastMCP  # noqa: E402
from claw.auth import AuthManager  # noqa: E402
from claw.grpc_client import AICodeClient  # noqa: E402

# ─── Config ───────────────────────────────────────────────────────────────────

def _resolve_adb() -> str:
    if val := os.environ.get("ANDROID_ADB"):
        return val
    if home := os.environ.get("ANDROID_HOME"):
        candidate = Path(home) / "platform-tools" / "adb"
        if candidate.exists():
            return str(candidate)
    if found := shutil.which("adb"):
        return found
    return "/home/pigo/Android/Sdk/platform-tools/adb"


ADB = _resolve_adb()
CLAW_SKILLS_DIR = SDK_ROOT / "skills" / "installed"
CLAUDE_SKILLS_DIR = Path.home() / ".claude" / "skills"

mcp = FastMCP(
    name="android-claw",
    instructions=(
        "Android AI expert backed by Google's AICode (Gemini) and AIDA. "
        "Use claw_ask for Android development questions, claw_ask_skill for guided "
        "migrations, claw_complete for in-file code completion, claw_list_skills to "
        "discover available migration playbooks. Device tools (claw_devices, "
        "claw_logcat, claw_screenshot, claw_shell, claw_ui_hierarchy, claw_install) "
        "require a connected Android device via ADB."
    ),
)

GRPC_TIMEOUT = 60  # seconds — prevents stalled gRPC calls from hanging forever

_auth = AuthManager()


def _token() -> str:
    """Get an OAuth token, trying all configured sources."""
    token = _auth.get_token()
    if not token:
        raise RuntimeError(
            "No auth token available. Configure one of: "
            "(1) API key via `claw config`, "
            "(2) OAuth via `claw auth`, "
            "(3) gcloud ADC (`gcloud auth application-default login`), "
            "(4) Android Studio running with the Claw plugin."
        )
    return token


def _generate(prompt: str, system: str | None = None, model: str = "") -> str:
    """Generate text using the best available backend.

    Prefers the Gemini REST API (faster, no Studio dependency) when an API key
    is configured; falls back to the AICode gRPC backend via OAuth token.
    """
    if _auth.has_api_key():
        from claw.gemini_client import GeminiClient  # noqa: PLC0415
        client = GeminiClient(api_key=_auth.api_key)
        result = client.generate(prompt, system=system, model=model or "gemini-2.5-flash")
        return result.text

    token = _token()
    with AICodeClient() as client:
        result = client.generate(
            prompt, system=system, token=token, timeout=GRPC_TIMEOUT
        )
        return result.text


# ─── Skill helpers ────────────────────────────────────────────────────────────

def _all_skill_dirs() -> dict[str, Path]:
    """Returns {name: skill_dir} from both skill sources, deduped by name (claw takes priority)."""
    skills: dict[str, Path] = {}
    for base in (CLAW_SKILLS_DIR, CLAUDE_SKILLS_DIR):
        if not base.exists():
            continue
        for d in sorted(base.iterdir()):
            if d.is_dir() and (d / "SKILL.md").exists():
                skills.setdefault(d.name, d)
    return skills


def _skill_description(content: str, fallback: str) -> str:
    """Extract description from already-read SKILL.md content."""
    for line in content.splitlines():
        if line.startswith("description:"):
            return line.split(":", 1)[1].strip()
    for line in content.splitlines():
        if line.startswith("#"):
            return line.lstrip("#").strip()
    return fallback


def _load_skill(name: str) -> tuple[str, str]:
    """Returns (skill_md_content, description). Raises ValueError if not found."""
    skills = _all_skill_dirs()
    if name not in skills:
        raise ValueError(f"Skill '{name}' not found. Available: {sorted(skills)}")
    content = (skills[name] / "SKILL.md").read_text(encoding="utf-8")
    return content, _skill_description(content, name)


# ─── ADB helper ───────────────────────────────────────────────────────────────

def _adb(*args: str, serial: str | None = None, timeout: int = 15) -> str:
    cmd = [ADB]
    if serial:
        cmd += ["-s", serial]
    cmd += list(args)
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "(no output)"
        raise RuntimeError(detail)
    return result.stdout.strip()


# ─── Gemini tools ─────────────────────────────────────────────────────────────

@mcp.tool()
def claw_ask(prompt: str, model: str = "") -> str:
    """
    Ask Google's Gemini any Android development question.

    Uses the Gemini REST API when an API key is configured (faster, no Studio
    needed), otherwise falls back to the AICode gRPC backend via OAuth.

    Best for: architecture decisions, Kotlin/Java questions, Jetpack APIs,
    Android best practices, debugging Android-specific issues.

    Args:
        prompt: Your question or task
        model: Gemini model override (REST only; e.g. 'gemini-2.5-pro')
    """
    return _generate(prompt, model=model)


@mcp.tool()
def claw_ask_skill(skill_name: str, prompt: str) -> str:
    """
    Ask a question guided by one of Google's official Android migration skills.

    The skill provides Google's canonical step-by-step methodology. Use this for
    migrations and structured Android modernization tasks.

    Args:
        skill_name: Skill directory name (use claw_list_skills to see options)
        prompt: Your specific question or what you want to migrate/do
    """
    skill_content, skill_desc = _load_skill(skill_name)
    system = (
        f"You are an Android expert following Google's official '{skill_desc}' methodology. "
        f"Apply the exact steps from this skill:\n\n{skill_content}"
    )
    return _generate(prompt, system=system)


@mcp.tool()
def claw_ask_docs(prompt: str, model: str = "") -> str:
    """
    Ask an Android question grounded in live Google Search results.

    Uses GoogleSearch grounding so answers reference current developer.android.com
    content rather than training data. Returns the answer plus source URLs.

    Requires Studio OAuth auth (gRPC path). Falls back to REST without sources
    if only an API key is configured.

    Best for: "what changed in API X?", version-specific behaviour, deprecation
    timelines, Jetpack release notes, and anything where staleness matters.

    Args:
        prompt: Your question
        model:  Gemini model override (REST fallback only)
    """
    _DOCS_SYSTEM = (
        "You are an expert Android developer. Answer using current Android "
        "documentation from developer.android.com. Cite specific APIs, version "
        "requirements, and migration paths where relevant."
    )
    grpc_token = _auth.get_token()
    if grpc_token:
        with AICodeClient() as client:
            result = client.generate(
                prompt,
                system=_DOCS_SYSTEM,
                token=grpc_token,
                timeout=GRPC_TIMEOUT,
                google_search=True,
            )
        answer = result.text
        if result.grounding_sources:
            sources = "\n".join(f"- {s}" for s in result.grounding_sources)
            answer += f"\n\nSources:\n{sources}"
        return answer

    # REST fallback — no grounding
    answer = _generate(prompt, system=_DOCS_SYSTEM, model=model)
    return (
        answer
        + "\n\n(Live sources unavailable — grounding requires Studio OAuth. "
        "Run `claw auth` to enable.)"
    )


@mcp.tool()
def claw_complete(
    file_path: str,
    file_content: str,
    cursor_line: int,
    cursor_column: int = 0,
) -> str:
    """
    Android-native code completion via AIDA (Android Studio's AI engine).

    Produces completions trained specifically on Android code — more accurate
    than general models for Kotlin/Java Android patterns.

    Args:
        file_path: Relative path of the file (e.g. app/src/.../MainActivity.kt)
        file_content: Full current content of the file
        cursor_line: Line number where completion is requested (0-indexed)
        cursor_column: Column position (default 0)
    """
    from claw.aida_client import AIDAClient, CompletionRequest  # noqa: PLC0415

    token = _token()
    with AIDAClient() as client:
        req = CompletionRequest(
            file_path=file_path,
            file_content=file_content,
            cursor_line=cursor_line,
            cursor_column=cursor_column,
        )
        result = client.complete_code(req, token=token)
        if not result or not result.completions:
            return "No completions returned."
        return "\n---\n".join(c.text for c in result.completions if c.text)


@mcp.tool()
def claw_quota() -> str:
    """Check remaining AICode (Gemini) quota from Android Studio auth."""
    token = _token()
    with AICodeClient() as client:
        quota = client.quota(token=token, timeout=15)
    if not quota:
        return "Could not retrieve quota."
    return "\n".join(f"{k}: {v}" for k, v in quota.items())


# ─── Skill tools ──────────────────────────────────────────────────────────────

@mcp.tool()
def claw_list_skills() -> str:
    """
    List all available Android skills (migration playbooks) from both
    android-claw's installed skills and ~/.claude/skills/.
    """
    skills = _all_skill_dirs()
    if not skills:
        return "No skills installed."
    lines = []
    for name, d in sorted(skills.items()):
        content = (d / "SKILL.md").read_text(encoding="utf-8")
        lines.append(f"- {name}\n  {_skill_description(content, name)}")
    return f"{len(skills)} skills available:\n\n" + "\n".join(lines)


@mcp.tool()
def claw_get_skill(skill_name: str) -> str:
    """
    Get the full content of a specific Android skill/playbook.

    Args:
        skill_name: Skill name (use claw_list_skills to see all options)
    """
    content, _ = _load_skill(skill_name)
    return content


@mcp.tool()
def claw_search_skills(query: str) -> str:
    """
    Search Android skills by keyword across names and descriptions.

    Args:
        query: Search keyword (e.g. 'compose', 'billing', 'navigation')
    """
    q = query.lower()
    matches = []
    for name, d in sorted(_all_skill_dirs().items()):
        content = (d / "SKILL.md").read_text(encoding="utf-8")
        desc = _skill_description(content, name)
        if q in name.lower() or q in desc.lower():
            matches.append(f"- {name}\n  {desc}")
    if not matches:
        return f"No skills found for: '{query}'"
    return f"Found {len(matches)} skill(s):\n\n" + "\n".join(matches)


# ─── Device tools ─────────────────────────────────────────────────────────────

@mcp.tool()
def claw_devices() -> str:
    """List all connected Android devices and emulators."""
    return _adb("devices", "-l")


@mcp.tool()
def claw_logcat(
    serial: str | None = None,
    lines: int = 100,
    tag_filter: str | None = None,
) -> str:
    """
    Read recent logcat output from a connected Android device.

    Args:
        serial: Device serial (optional, uses first device if omitted)
        lines: Number of recent lines to return (default: 100, must be > 0)
        tag_filter: Logcat filter tag (e.g. 'MyTag:D *:S')
    """
    if lines <= 0:
        raise ValueError("lines must be a positive integer")
    cmd = ["logcat", "-d"]
    if tag_filter:
        cmd += tag_filter.split()
    output = _adb(*cmd, serial=serial)
    return "\n".join(output.splitlines()[-lines:])


@mcp.tool()
def claw_screenshot(serial: str | None = None) -> str:
    """
    Capture a screenshot from a connected Android device.
    Saves the PNG to /tmp and returns its path and base64 content.

    Args:
        serial: Device serial (optional)
    """
    remote = "/data/local/tmp/android_claw_screen.png"

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        local = Path(tmp.name)

    try:
        _adb("shell", "screencap", "-p", remote, serial=serial, timeout=10)
        _adb("pull", remote, str(local), serial=serial, timeout=10)
        _adb("shell", "rm", remote, serial=serial, timeout=5)

        raw = local.read_bytes()
        size_kb = len(raw) // 1024
        encoded = base64.b64encode(raw).decode()
        return f"Screenshot saved: {local} ({size_kb} KB)\nbase64:{encoded}"
    finally:
        local.unlink(missing_ok=True)


@mcp.tool()
def claw_shell(command: str, serial: str | None = None) -> str:
    """
    Run an adb shell command on a connected Android device.
    WARNING: The command runs with device shell privileges — only pass trusted input.

    Args:
        command: Shell command to run (e.g. 'pm list packages -3')
        serial: Device serial (optional)
    """
    return _adb("shell", command, serial=serial) or "(no output)"


@mcp.tool()
def claw_ui_hierarchy(serial: str | None = None) -> str:
    """
    Dump the current UI hierarchy from a connected Android device.

    Args:
        serial: Device serial (optional)
    """
    remote = "/data/local/tmp/android_claw_ui.xml"

    with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as tmp:
        local = Path(tmp.name)

    try:
        _adb("shell", "uiautomator", "dump", remote, serial=serial, timeout=15)
        _adb("pull", remote, str(local), serial=serial, timeout=10)
        _adb("shell", "rm", remote, serial=serial, timeout=5)

        xml = local.read_text(encoding="utf-8")
        return xml[:8000] + "\n...(truncated)" if len(xml) > 8000 else xml
    finally:
        local.unlink(missing_ok=True)


@mcp.tool()
def claw_install(apk_path: str, serial: str | None = None) -> str:
    """
    Install an APK to a connected Android device.

    Args:
        apk_path: Absolute path to the APK file
        serial: Device serial (optional)
    """
    if not Path(apk_path).exists():
        raise FileNotFoundError(f"APK not found: {apk_path}")
    return _adb("install", "-r", apk_path, serial=serial, timeout=60)


@mcp.tool()
def claw_maven_version(group_id: str, artifact_id: str) -> str:
    """
    Get the latest stable version of any Android/Maven library from Maven Central.

    Args:
        group_id: Maven group ID (e.g. 'androidx.compose.ui')
        artifact_id: Maven artifact ID (e.g. 'ui')
    """
    q = urllib.parse.quote(f"g:{group_id} AND a:{artifact_id}")
    url = f"https://search.maven.org/solrsearch/select?q={q}&rows=1&wt=json"
    req = urllib.request.Request(url, headers={"User-Agent": "android-claw/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
    except Exception as exc:
        raise RuntimeError(f"Maven Central lookup failed: {exc}") from exc
    docs = data.get("response", {}).get("docs", [])
    if not docs:
        raise ValueError(f"Artifact not found: {group_id}:{artifact_id}")
    version = docs[0]["latestVersion"]
    return (
        f"{group_id}:{artifact_id}\n"
        f"Latest stable: {version}\n\n"
        f'implementation("{group_id}:{artifact_id}:{version}")'
    )


@mcp.tool()
def claw_dependency_check(project_dir: str) -> str:
    """
    Check all Gradle dependencies against Maven Central for available updates.

    Parses gradle/libs.versions.toml (Gradle version catalog) first, then falls
    back to scanning build.gradle / build.gradle.kts files. Resolves version
    catalog refs to actual version strings before querying.

    Args:
        project_dir: Absolute path to the Android project root
    """
    root = Path(project_dir).resolve()
    if not root.exists():
        raise FileNotFoundError(f"Project directory not found: {project_dir}")

    # {name → (group, artifact, current_version)}
    deps: dict[str, tuple[str, str, str]] = {}

    toml_candidates = [root / "gradle" / "libs.versions.toml", root / "libs.versions.toml"]
    toml_path = next((p for p in toml_candidates if p.exists()), None)

    if toml_path:
        with open(toml_path, "rb") as f:
            catalog = tomllib.load(f)
        versions = catalog.get("versions", {})
        for lib_name, lib_def in catalog.get("libraries", {}).items():
            if isinstance(lib_def, str):
                # "group:artifact:version" shorthand
                parts = lib_def.split(":")
                if len(parts) == 3:
                    deps[lib_name] = (parts[0], parts[1], parts[2])
                continue
            group = lib_def.get("group", "")
            artifact = lib_def.get("name", "")
            if not group or not artifact:
                module = lib_def.get("module", "")
                if ":" in module:
                    group, artifact = module.split(":", 1)
            ver = lib_def.get("version", "")
            if isinstance(ver, dict):
                ver = versions.get(ver.get("ref", ""), "")
            if group and artifact and ver:
                deps[lib_name] = (group, artifact, str(ver))
    else:
        # Fallback: extract quoted coordinates from build files
        gradle_files = list(root.rglob("build.gradle")) + list(root.rglob("build.gradle.kts"))
        coord_re = re.compile(r'"([a-zA-Z0-9._-]+):([a-zA-Z0-9._-]+):([0-9][^"]+)"')
        for gf in gradle_files:
            try:
                content = gf.read_text(encoding="utf-8")
            except OSError:
                continue
            for m in coord_re.finditer(content):
                group, artifact, ver = m.group(1), m.group(2), m.group(3).strip()
                key = f"{group}:{artifact}"
                deps.setdefault(key, (group, artifact, ver))

    if not deps:
        return (
            "No dependencies found. Ensure the project contains "
            "gradle/libs.versions.toml or build.gradle files with quoted coordinates."
        )

    def _check_one(item: tuple[str, tuple[str, str, str]]) -> tuple[str, str, str, str, str | None]:
        name, (group, artifact, current) = item
        q = urllib.parse.quote(f"g:{group} AND a:{artifact}")
        url = f"https://search.maven.org/solrsearch/select?q={q}&rows=1&wt=json"
        req = urllib.request.Request(url, headers={"User-Agent": "android-claw/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read())
            docs = data.get("response", {}).get("docs", [])
            latest: str | None = docs[0]["latestVersion"] if docs else None
        except Exception:
            latest = None
        return name, group, artifact, current, latest

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(_check_one, deps.items()))

    outdated, up_to_date, unknown = [], [], []
    for name, group, artifact, current, latest in results:
        coord = f"{group}:{artifact}"
        if latest is None:
            unknown.append(f"  {name} ({coord}:{current}) — not found on Maven Central")
        elif latest == current:
            up_to_date.append(f"  {name} ({coord}:{current})")
        else:
            outdated.append(f"  {name} ({coord}) {current}  →  {latest}")

    parts = []
    if outdated:
        parts.append(f"OUTDATED ({len(outdated)}):\n" + "\n".join(outdated))
    if up_to_date:
        parts.append(f"UP TO DATE ({len(up_to_date)}):\n" + "\n".join(up_to_date))
    if unknown:
        parts.append(f"NOT FOUND ON MAVEN CENTRAL ({len(unknown)}):\n" + "\n".join(unknown))

    header = (
        f"Checked {len(results)} dependencies — "
        f"{len(outdated)} outdated, {len(up_to_date)} current, {len(unknown)} unknown.\n\n"
    )
    return header + "\n\n".join(parts)


# ─── Gradle helpers ───────────────────────────────────────────────────────────

def _find_gradlew(project_dir: str) -> Path:
    """Locate gradlew starting from project_dir, walking up if needed."""
    root = Path(project_dir).resolve()
    if not root.exists():
        raise FileNotFoundError(f"Project directory not found: {project_dir}")
    for directory in [root, *root.parents]:
        candidate = directory / "gradlew"
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        f"gradlew not found in {project_dir} or any parent directory. "
        "Make sure you are pointing at an Android project root."
    )


def _run_gradle(
    project_dir: str,
    *tasks: str,
    extra_args: list[str] | None = None,
    timeout: int = 300,
) -> str:
    """Run Gradle tasks and return a trimmed, readable summary."""
    gradlew = _find_gradlew(project_dir)
    root = gradlew.parent

    cmd = [str(gradlew), "--console=plain", *tasks, *(extra_args or [])]
    result = subprocess.run(
        cmd, cwd=str(root), capture_output=True, text=True, timeout=timeout
    )

    combined = result.stdout + ("\n" + result.stderr if result.stderr.strip() else "")
    lines = combined.splitlines()

    # Pull error lines for context when they're not already in the tail
    error_keywords = ("error:", "FAILED", "> Task", "Exception in", "BUILD FAILED")
    errors = [l for l in lines if any(k in l for k in error_keywords)]
    tail = lines[-100:]

    body = "\n".join(tail)
    if errors and result.returncode != 0:
        error_block = "\n".join(dict.fromkeys(errors)[:30])  # deduped
        if error_block not in body:
            body = error_block + "\n\n---\n\n" + body

    status = "BUILD SUCCESSFUL" if result.returncode == 0 else "BUILD FAILED"
    return f"{status} (exit {result.returncode})\n\n{body}"


def _find_r8_jar() -> Path | None:
    """Locate r8.jar from the Gradle cache (populated after any AGP build)."""
    gradle_cache = Path.home() / ".gradle" / "caches"
    if not gradle_cache.exists():
        return None
    candidates = sorted(
        gradle_cache.rglob("r8*.jar"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for jar in candidates:
        if "com.android.tools.r8" in str(jar):
            return jar
    return None


# ─── Gradle tools ─────────────────────────────────────────────────────────────

@mcp.tool()
def claw_build(
    project_dir: str,
    variant: str = "debug",
    module: str = "app",
) -> str:
    """
    Build an Android project using Gradle.

    Args:
        project_dir: Absolute path to the Android project root (where gradlew lives)
        variant: Build variant — 'debug' or 'release' (default: 'debug')
        module: Gradle module name (default: 'app')
    """
    if variant not in ("debug", "release"):
        raise ValueError(f"Invalid variant '{variant}'. Use 'debug' or 'release'.")
    task = f":{module}:assemble{variant.capitalize()}"
    return _run_gradle(project_dir, task, timeout=300)


@mcp.tool()
def claw_test(
    project_dir: str,
    module: str = "app",
    connected: bool = False,
) -> str:
    """
    Run unit tests (or instrumented tests) for an Android project.

    Args:
        project_dir: Absolute path to the Android project root
        module: Gradle module name (default: 'app')
        connected: Run instrumented tests on a connected device (default: False)
    """
    task = f":{module}:connectedDebugAndroidTest" if connected else f":{module}:test"
    timeout = 600 if connected else 300
    return _run_gradle(project_dir, task, timeout=timeout)


@mcp.tool()
def claw_lint(
    project_dir: str,
    module: str = "app",
    variant: str = "debug",
) -> str:
    """
    Run Android lint and return the top issues found.

    Args:
        project_dir: Absolute path to the Android project root
        module: Gradle module name (default: 'app')
        variant: Build variant to lint (default: 'debug')
    """
    import xml.etree.ElementTree as ET

    task = f":{module}:lint{variant.capitalize()}"
    gradle_out = _run_gradle(project_dir, task, timeout=300)

    # Find the XML lint report
    root = _find_gradlew(project_dir).parent
    report_paths = sorted(
        root.rglob(f"lint-results-{variant}.xml"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )

    if not report_paths:
        return gradle_out  # no XML report — return raw Gradle output

    try:
        tree = ET.parse(report_paths[0])
        issues = []
        for issue in tree.getroot().findall("issue"):
            severity = issue.get("severity", "Warning")
            if severity not in ("Error", "Fatal", "Warning"):
                continue
            summary = issue.get("summary", "")
            loc_el = issue.find("location")
            loc = ""
            if loc_el is not None:
                f = Path(loc_el.get("file", "")).name
                line = loc_el.get("line", "")
                loc = f" — {f}:{line}" if line else f" — {f}"
            issues.append(f"[{severity}] {summary}{loc}")

        if not issues:
            return f"{gradle_out}\n\nNo lint issues found."

        report = "\n".join(issues[:50])
        suffix = f"\n... ({len(issues) - 50} more)" if len(issues) > 50 else ""
        return f"{gradle_out}\n\n{len(issues)} lint issue(s):\n\n{report}{suffix}"

    except ET.ParseError as exc:
        return f"{gradle_out}\n\n(Could not parse lint XML: {exc})"


@mcp.tool()
def claw_gradle(
    project_dir: str,
    task: str,
    extra_args: str = "",
) -> str:
    """
    Run any Gradle task in an Android project.

    Args:
        project_dir: Absolute path to the Android project root
        task: Gradle task to run (e.g. ':app:dependencies', 'clean')
        extra_args: Additional Gradle arguments space-separated (e.g. '--info')
    """
    args = extra_args.split() if extra_args.strip() else []
    return _run_gradle(project_dir, task, extra_args=args, timeout=300)


@mcp.tool()
def claw_symbolicate(
    mapping_file: str,
    stacktrace: str,
    project_dir: str = "",
) -> str:
    """
    Symbolicate an obfuscated Android crash stacktrace using R8 retrace.

    Requires a mapping.txt file produced by a release build (R8/ProGuard).
    Locates r8.jar automatically from the Gradle build cache.

    Args:
        mapping_file: Absolute path to the mapping.txt file
        stacktrace: The obfuscated crash stacktrace text
        project_dir: Project root (optional, helps locate r8.jar faster)
    """
    mapping = Path(mapping_file)
    if not mapping.exists():
        raise FileNotFoundError(f"Mapping file not found: {mapping_file}")

    r8_jar = _find_r8_jar()
    if not r8_jar:
        return (
            "r8.jar not found in Gradle cache (~/.gradle/caches/). "
            "Run a release build first so Gradle downloads R8, "
            "or install it via: sdk install r8 (if using SDKMAN).\n\n"
            "Alternatively run manually:\n"
            "  java -cp /path/to/r8.jar com.android.tools.r8.retrace.Retrace "
            f"  {mapping_file} <stacktrace.txt>"
        )

    # Write stacktrace to a temp file
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".txt", delete=False, encoding="utf-8"
    ) as tmp:
        tmp.write(stacktrace)
        trace_file = Path(tmp.name)

    try:
        result = subprocess.run(
            [
                "java", "-cp", str(r8_jar),
                "com.android.tools.r8.retrace.Retrace",
                str(mapping), str(trace_file),
            ],
            capture_output=True, text=True, timeout=60,
        )
        output = result.stdout or result.stderr
        return output.strip() or "(retrace produced no output)"
    finally:
        trace_file.unlink(missing_ok=True)


if __name__ == "__main__":
    mcp.run(transport="stdio")
