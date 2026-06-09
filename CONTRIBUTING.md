# Contributing

## What to contribute

- New MCP tools in `mcp/server.py`
- Fixes to `src/claw/` (auth, gRPC client, AIDA client, proxy)
- Proto improvements (`proto/aicode.proto`)
- Additional Android skills (see `skills/installed/` for format)
- Bug reports with reproduction steps

## Setup

```bash
git clone https://github.com/kariemSeiam/android-claw
cd android-claw
python -m venv .venv
.venv/bin/pip install -e ".[mcp,dev]"
```

## Before submitting

- `mcp/server.py` must import cleanly: `python -c "import ast; ast.parse(open('mcp/server.py').read())"`
- No secrets or credentials in any file
- No compiled `.class` files or `.jar` files from third parties
- New tools need a docstring with an `Args:` section (FastMCP uses it for the MCP tool schema)
- Follow the existing dual-backend pattern in `_generate()` — REST for API key, gRPC otherwise

## Proto changes

If you update `proto/aicode.proto`, regenerate the stubs and commit them:

```bash
pip install grpcio-tools
python -m grpc_tools.protoc \
    -I proto \
    --python_out=proto \
    --grpc_python_out=proto \
    proto/aicode.proto
```

## Commit style

```
feat: add claw_ask_docs with GoogleSearch grounding
fix: handle empty stderr in _adb error path
refactor: deduplicate skill directory loading
```

## Pull request checklist

- [ ] Server imports cleanly (`ast.parse`)
- [ ] No secrets committed
- [ ] New tool has docstring with `Args:`
- [ ] Tested locally against a real device or auth source
