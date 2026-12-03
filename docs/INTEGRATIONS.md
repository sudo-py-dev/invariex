# Connecting invariex to Claude Code, Cursor, Codex & other agents

Invariex ships an **MCP server** (Model Context Protocol) over stdio, so any
MCP-capable agent can use it. The server has **no third-party dependencies**, so
`uvx`/`pipx` can launch it anywhere.

**No API key needed.** Like other MCP servers, invariex does not call an LLM
itself when it is plugged into an agent: *your* agent's model (Claude in Claude
Code, whatever model Cursor or Codex runs) drives the hunt through invariex's
tools. Invariex keeps the parts that must not depend on the model's word: the
bounded checker, the sandbox, the revision budget, and the prove-it gate that
re-runs every reproduction itself before anything becomes a finding.

## What the agent gets

**Start here** (host-driven hunt, no key):

| Tool | What it does |
|------|--------------|
| `invariex_session_start` | Open a hunt on a repo: returns a session id, the riskiest files and the workflow |
| `invariex_find_targets`, `invariex_read_file`, `invariex_grep` | Read the repo (output fenced as untrusted data) |
| `invariex_write_file`, `invariex_run_differential`, `invariex_check_model_sanity` | Write a model and validate it against the real code |
| `invariex_run_check` (+ `invariex_run_tlc`, `invariex_run_z3`, `invariex_write_lean`, `invariex_lean_build`) | Look for an interleaving that breaks an invariant |
| `invariex_scaffold_repro`, `invariex_write_test`, `invariex_run_test` | Prove a lead with a failing test (sandboxed) |
| `invariex_write_patch` | Propose a fix; verified fail -> pass on finish |
| `invariex_log_revision` | Spend one unit of the model-revision budget |
| `invariex_session_finish` | Server re-runs the repro, verifies the fix, writes SARIF/Markdown/codehawk reports |

Every tool except `invariex_session_start` takes the `session` id.

**Also available:**

| Tool | What it does |
|------|--------------|
| `invariex_list_specs` | List the built-in concurrency spec models |
| `invariex_check` | Bounded-check one built-in spec and return a verdict, search statistics, and any counterexample schedule |
| `invariex_report` | Return the Markdown report for a stored job |
| `invariex_languages` | List supported languages/repro backends, or detect a repo's |
| `invariex_scan` | Autonomous scan that calls the Anthropic API from the server (only with `ANTHROPIC_API_KEY`), or checks a built-in `spec` offline |

The server also sends MCP `instructions` describing this flow, and a **`hunt`
prompt** (in Claude Code: `/mcp__invariex__hunt`), so you can just say
*"hunt for races in this repo with invariex"*.

`invariex_check` accepts a built-in `spec`, an optional `max_threads` cap, and an
optional `max_states` budget for exhaustive exploration. It returns readable text
and `structuredContent` with a `verdict` of `ok`, `violation`, `deadlock`, or
`inconclusive`. `ok` covers the reported bounds. When the state budget cuts off
exploration, an unsuccessful fallback sample yields `inconclusive`. A violation
in the initial state has an empty schedule because it requires no steps.

## The launch command

Everything below runs the same server. Pick whichever matches how you installed it:

```bash
# Installed on your PATH (uv tool install / pipx install / editable checkout):
invariex mcp
# or, without installing, straight from GitHub with uv:
uvx --from git+https://github.com/sudo-py-dev/invariex invariex-mcp
# or module form:
python -m invariex.mcp
```

The server reads repos under its working directory by default (the project the
client launched it in). To allow other locations, set `INVARIEX_ALLOWED_ROOTS`
(`:`-separated). Code that runs (models, tests, patches) goes through the
sandbox; see the README.

Optional environment variables (see `invariex/config.py`):

- `INVARIEX_ALLOWED_ROOTS` - extra directories the server may scan.
- `INVARIEX_MCP_TOOLS` - which tools `tools/list` advertises: `core` (default, the
  prove-it loop), `all`, or a comma list of tool names. Every tool stays callable.
- `TURSO_DATABASE_URL` + `TURSO_AUTH_TOKEN` - store jobs in a remote Turso
  database instead of a local file. Add `INVARIEX_DB_SYNC=1` for an embedded replica.
- `ANTHROPIC_API_KEY` - *optional*, only for the autonomous `invariex_scan` and the
  CLI `scan`. Not needed for the host-driven tools above.

---

## Claude Code (CLI)

```bash
# Project scope (writes .mcp.json in the repo), launched via uvx:
claude mcp add invariex -s project -- \
  uvx --from git+https://github.com/sudo-py-dev/invariex invariex-mcp

# Or if invariex is installed on your PATH:
claude mcp add invariex -- invariex mcp
```

Or commit a `.mcp.json` at the project root so everyone on the team gets it:

```json
{
  "mcpServers": {
    "invariex": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--from", "git+https://github.com/sudo-py-dev/invariex", "invariex-mcp"]
    }
  }
}
```

Then in a session: `/mcp` to confirm it's connected, and ask Claude to
"hunt for races in this repo with invariex", or run `/mcp__invariex__hunt`.
Claude drives the hunt with your existing Claude Code login; no API key.

## Claude Desktop

Edit `claude_desktop_config.json`
(macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`,
Windows: `%APPDATA%\Claude\claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "invariex": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/sudo-py-dev/invariex", "invariex-mcp"]
    }
  }
}
```

Restart Claude Desktop; the tools appear under the 🔌 menu. Claude Desktop starts
servers outside any project, so add `"env": { "INVARIEX_ALLOWED_ROOTS": "/path/to/code" }`
to let it scan your repos.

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

## VS Code (GitHub Copilot agent mode)

Create `.vscode/mcp.json`:

```json
{
  "servers": {
    "invariex": { "type": "stdio", "command": "invariex", "args": ["mcp"] }
  }
}
```

## Gemini CLI

Add to `~/.gemini/settings.json` (or `.gemini/settings.json` in the project):

```json
{
  "mcpServers": {
    "invariex": { "command": "invariex", "args": ["mcp"] }
  }
}
```

## OpenAI Codex CLI

```bash
codex mcp add invariex -- invariex mcp
```

or edit `~/.codex/config.toml`:

```toml
[mcp_servers.invariex]
command = "uvx"
args = ["--from", "git+https://github.com/sudo-py-dev/invariex", "invariex-mcp"]
```

## Windsurf / Cline / Zed and other MCP clients

They all take the same shape, a `command` + `args` that start a stdio MCP
server. Use:

```json
{ "command": "invariex", "args": ["mcp"] }
```

or the `uvx --from git+https://github.com/sudo-py-dev/invariex invariex-mcp`
form if `invariex` is not installed globally.

## Custom bots & LangChain-style agents

Agents without MCP support connect through the server's plain
JSON-RPC-over-stdio interface (or wrap `invariex` as a function/tool in your agent
framework). Minimal client:

```python
import json, subprocess

proc = subprocess.Popen(
    ["invariex", "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
)


def rpc(method, params=None, _id=[0]):
    _id[0] += 1
    proc.stdin.write(
        json.dumps({"jsonrpc": "2.0", "id": _id[0], "method": method, "params": params or {}})
        + "\n"
    )
    proc.stdin.flush()
    return json.loads(proc.stdout.readline())


rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
proc.stdin.flush()

print(rpc("tools/list"))
print(rpc("tools/call", {"name": "invariex_check", "arguments": {"spec": "toctou"}}))
```

Expose `rpc("tools/call", ...)` as a function/tool to your bot and it can drive
`invariex` directly, the same tools Claude Code and Cursor see.

## Verifying a connection by hand

```bash
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  | invariex mcp
```

You should see an `initialize` result (with `instructions`) and a `tools/list`
result with the `invariex_*` tools.
