# Connecting invariex to Claude Code, Cursor, Codex, Grok & other agents

Invariex ships an **MCP server** (Model Context Protocol) over stdio, so any
MCP-capable agent can call it as a tool. The server has **no third-party
dependencies**, so `uvx`/`pipx` can launch it anywhere.

## What the agent gets

Once connected, the agent sees four tools:

| Tool | What it does |
|------|--------------|
| `invariex_list_specs` | List the built-in concurrency spec models |
| `invariex_check` | Bounded-check one spec; returns a counterexample schedule or OK |
| `invariex_scan` | Scan a repo for concurrency/distributed bugs (proven findings only) |
| `invariex_report` | Return the Markdown report for a stored scan job |
| `invariex_languages` | List supported languages/repro backends, or detect a repo's |

## The launch command

Everything below runs the same server. Pick whichever matches how you installed it:

```bash
# From a source checkout (editable install):
invariex mcp
# or, without installing, straight from the repo with uv:
uvx --from git+https://github.com/sudo-py-dev/invariex invariex-mcp
# or module form:
python -m invariex.mcp
```

Optional environment variables (see `invariex/config.py`):

- `ANTHROPIC_API_KEY` — enables the real Claude agent for `invariex_scan` (otherwise
  `invariex_scan` runs the offline dry-run agent and needs a `spec`).
- `TURSO_DATABASE_URL` + `TURSO_AUTH_TOKEN` — store jobs in a remote Turso
  database instead of a local file. Add `INVARIEX_DB_SYNC=1` for an embedded replica.

---

## Claude Code (CLI)

```bash
# Project scope (writes .mcp.json in the repo), launched via uvx:
claude mcp add invariex -s project -- \
  uvx --from git+https://github.com/sudo-py-dev/invariex invariex-mcp

# Or if invariex is installed on your PATH:
claude mcp add invariex -- invariex mcp
```

Then in a session: `/mcp` to confirm it's connected, and ask Claude to
"check the toctou spec with invariex" or "scan this repo for races."

## Claude Desktop

Edit `claude_desktop_config.json`
(macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`,
Windows: `%APPDATA%\Claude\claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "invariex": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/sudo-py-dev/invariex", "invariex-mcp"],
      "env": { "ANTHROPIC_API_KEY": "sk-ant-..." }
    }
  }
}
```

Restart Claude Desktop; the tools appear under the 🔌 menu.

## Cursor

Create `.cursor/mcp.json` in your project (or the global `~/.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "invariex": {
      "command": "invariex",
      "args": ["mcp"]
    }
  }
}
```

Enable it in **Settings → MCP**, then use it from Composer/Agent.

## OpenAI Codex CLI

Codex reads `~/.codex/config.toml`:

```toml
[mcp_servers.invariex]
command = "uvx"
args = ["--from", "git+https://github.com/sudo-py-dev/invariex", "invariex-mcp"]
```

## Windsurf / Cline / Zed and other MCP clients

They all take the same shape — a `command` + `args` that start a stdio MCP
server. Use:

```json
{ "command": "invariex", "args": ["mcp"] }
```

or the `uvx --from git+https://github.com/sudo-py-dev/invariex invariex-mcp`
form if `invariex` is not installed globally.

## Grok / custom bots & LangChain-style agents

Grok's app has no MCP slot today, so connect through the server's plain
JSON-RPC-over-stdio interface (or wrap `invariex` as a function/tool in your agent
framework). Minimal client:

```python
import json, subprocess

proc = subprocess.Popen(
    ["invariex", "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
)

def rpc(method, params=None, _id=[0]):
    _id[0] += 1
    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": _id[0],
                                 "method": method, "params": params or {}}) + "\n")
    proc.stdin.flush()
    return json.loads(proc.stdout.readline())

rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}})
proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
proc.stdin.flush()

print(rpc("tools/list"))
print(rpc("tools/call", {"name": "invariex_check", "arguments": {"spec": "toctou"}}))
```

Expose `rpc("tools/call", ...)` as a function/tool to your bot and it can drive
`invariex` directly — the same tools Claude Code and Cursor see.

## Verifying a connection by hand

```bash
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  | invariex mcp
```

You should see an `initialize` result and a `tools/list` result with the four
`c2_*` tools.
