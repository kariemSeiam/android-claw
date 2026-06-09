#!/usr/bin/env bash
set -euo pipefail

REPO_URL="https://github.com/kariemSeiam/android-claw"
INSTALL_DIR="${ANDROID_CLAW_DIR:-$HOME/android-claw}"

echo "android-claw installer"
echo "Target: $INSTALL_DIR"
echo

if [ -d "$INSTALL_DIR/.git" ]; then
    echo "Updating existing install..."
    git -C "$INSTALL_DIR" pull --ff-only
else
    echo "Cloning..."
    git clone "$REPO_URL" "$INSTALL_DIR"
fi

cd "$INSTALL_DIR"

echo "Creating virtual environment..."
python3 -m venv .venv

echo "Installing dependencies..."
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet -e ".[mcp]"

echo
echo "Done. Next steps:"
echo
echo "  1. Configure auth (pick one):"
echo "     .venv/bin/claw config --api-key YOUR_KEY    # Gemini API key"
echo "     gcloud auth application-default login        # gcloud ADC"
echo "     .venv/bin/claw auth login                    # Studio OAuth"
echo
echo "  2. Add to Claude Code (~/.mcp.json or .mcp.json):"
echo "     {"
echo "       \"mcpServers\": {"
echo "         \"android-claw\": {"
echo "           \"command\": \"$INSTALL_DIR/.venv/bin/python\","
echo "           \"args\": [\"$INSTALL_DIR/mcp/server.py\"]"
echo "         }"
echo "       }"
echo "     }"
echo
echo "  3. Restart Claude Code and run /mcp to confirm 21 tools are connected."
