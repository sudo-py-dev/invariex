<p align="center">
  <img src="https://raw.githubusercontent.com/sudo-py-dev/invariex/main/assets/logo.svg" alt="Invariex" width="460">
</p>

<p align="center">
  <b>A neurosymbolic bug hunter: it proves the bug before it reports it.</b>
</p>

<p align="center">
  <a href="https://pypi.org/project/invariex/"><img src="https://img.shields.io/pypi/v/invariex.svg?cacheSeconds=3600" alt="PyPI"></a>
  <a href="https://github.com/sudo-py-dev/invariex/actions/workflows/ci.yml"><img src="https://github.com/sudo-py-dev/invariex/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/sudo-py-dev/invariex/actions/workflows/bench.yml"><img src="https://github.com/sudo-py-dev/invariex/actions/workflows/bench.yml/badge.svg" alt="Upstream regression benchmark"></a>
  <img src="https://img.shields.io/badge/license-Apache--2.0-blue.svg" alt="License: Apache-2.0">
  <img src="https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+">
  <a href="https://github.com/astral-sh/uv"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json" alt="uv"></a>
  <a href="https://github.com/astral-sh/ruff"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json" alt="Ruff"></a>
  <img src="https://img.shields.io/badge/MCP-ready-7c6cff" alt="MCP ready">
</p>

---

Invariex infers what your code is *supposed* to do, writes it as a small formal
model with invariants, bounded-checks that model for an execution that breaks an
invariant, and then **proves every finding with a real failing test** before it
reaches the report. **No test, no finding.**

It targets the bugs that slip past linters and unit tests: concurrency and
distributed-systems defects: data races, thread-safety violations, check-then-act
(TOCTOU) races, lease/consensus mistakes, lost updates, and double-charge bugs.

```text
intent  →  check  →  triage  →  prove  →  fix
  │                     │                  │
  └── revise model ─────┘       re-check ──┘
```

<table>
<tr><td width="50%" valign="top">

### ✦ Why it's different
- **Proof, not suspicion** - the report only contains bugs with a failing repro test.
- **Honest bounds** - every finding states its checked bound; never a false "proven everywhere".
- **Language-agnostic core** - reasons over an abstract interleaving model, not source text.
- **Driveable anywhere** - CLI, MCP server, or importable library.
- **Resumable** - job state is one JSON file per job, written atomically, owner-only.

</td><td width="50%" valign="top">

### ✦ What it catches
- Data races & thread-safety violations
- Check-then-act (TOCTOU) races
- Lost updates (incl. lost money)
- Lease / consensus revocation bugs
- Double-charge / double-spend
- Crash/recovery, retry and failure-path bugs (fsync retry, stale leader)
- Non-linearizable objects (caches, queues, stores) with **no invariant written at all**
- Deadlocks, and livelocks in retry loops (checked under weak fairness)
- Races the GIL hides, by stress-testing on free-threaded (no-GIL) CPython
- …any invariant you can state

</td></tr>
</table>

> **Status:** alpha. The orchestrator, JSON job store, agent tool-use
> loop, bounded checker, prove-it gate, SARIF/Markdown reporting, and the MCP
> server all run today. Formal lowering (code → model) and language-specific repro
> harnesses are wired as optional, gracefully-degrading backends.

---

## 🚀 Quick start

```bash
pip install invariex        # or: uv tool install invariex, pipx install invariex
invariex check toctou       # bounded-check a built-in example (no API key)
```

To hack on the source instead, clone the repo and use [`uv`](https://docs.astral.sh/uv/):
`uv sync`, then `uv run invariex check toctou`.

You'll see a concrete counterexample schedule, the exact interleaving that
breaks the invariant.

<details>
<summary>Real output, unedited</summary>

```text
$ invariex check toctou --trace
COUNTEREXAMPLE (TOCTOU: resource created more than once) within N<=2 threads, K<=2 ops/thread
  schedule: T0:check_absent -> T1:check_absent -> T1:create -> T0:create
  preemptions: 1, steps: 4 (minimal: fewest preemptions, then fewest steps)
  1. T0:check_absent   ok_to_create: {0: False, 1: False} -> {0: True, 1: False}
  2. T1:check_absent   ok_to_create: {0: True, 1: False} -> {0: True, 1: True}
  3. T1:create   exists: False -> True; creates: 0 -> 1
  4. T0:create   creates: 1 -> 2
```

The schedule is the *easiest* one that breaks the invariant: the fewest preemptive
context switches, then the fewest steps. `--trace` prints each step with only the state
it changed.

The checker exits non-zero when it finds a counterexample, so this slots into CI.

</details>

## Updating and versions

Check which version you are on:

```bash
invariex --version
```

Update the way you installed it:

| How you installed | How to update |
| --- | --- |
| `pip install invariex` | `pip install -U invariex` |
| `uv tool install invariex` | `uv tool upgrade invariex` |
| `pipx install invariex` | `pipx upgrade invariex` |
| source checkout | `git pull && uv sync` |

**The MCP server updates with the package.** Your AI client launches whatever
`invariex-mcp` resolves to, so after upgrading, the client picks up the new version
the next time it starts the server. Nothing to re-register. Two notes for `uvx`
setups: `uvx` caches, so refresh with `uvx --refresh --from invariex invariex-mcp`
or pin an exact version (`uvx --from invariex==0.1.0 invariex-mcp`) when you want
the update to be a deliberate step.

**Predictable releases.** Every release is a git tag, a PyPI version and an entry
in [CHANGELOG.md](https://github.com/sudo-py-dev/invariex/blob/main/CHANGELOG.md).
Versions follow semver: patch for fixes, minor for features, major for breaking
changes. The version lives in exactly one place (`invariex/__init__.py`) and the
release workflow refuses a tag that does not match it, so the version you install
always matches the tag it was built from.

## Optional dependencies

There are no hard dependencies. Everything below is optional. When one is
missing, invariex says so (a "not installed", "SKIPPED" or "UNAVAILABLE" result)
or falls back to something else. It never reports a pass because a tool was absent.

| Optional tool | Used for | Without it |
| --- | --- | --- |
| Lean (`lake` or `lean`) | `lean_build` | Returns `SKIPPED` with `skipped=true`, `reason`, `fallback`. Nothing else uses Lean: `run_check` is a pure-Python checker, so verdicts are the same. |
| `z3` | `run_z3` | Reports Z3 not installed. Use `run_check`. |
| `tlc`, or `java` plus the `TLA2TOOLS_JAR` env var | `run_tlc` | Reports TLC not installed. Use `run_check`. |
| `anthropic` (`uv sync --extra llm`) | The LLM agent for `scan` | The offline agent checks the `--spec` you give it. |
| `semgrep` | Variant search | Falls back to a regex search and says so. |
| Stress toolchain: `go`, `cc`, `c++`, `cargo`, `python3` for Go, C, C++, Rust, Python | `run_stress` | Returns `UNAVAILABLE`: nothing ran, infer nothing. |
| A free-threaded CPython (`uv python install 3.14t`; point `INVARIEX_FT_PYTHON` at a venv python built on it) | `run_stress` with `free_threaded` | Returns `UNAVAILABLE`. The default Python stress mode still runs. |
| The test runner named in a reproduction command (`pytest`, `cargo`, ...) | `run_test`, reproduction re-runs | Reports the runner is not installed; no finding is confirmed. |
| `git` | Verifying a fix patch | The fix stays `unverified`. |

**Not ignorable for running real code: a sandbox backend.** Reproductions, tests,
stress runs and agent-written models execute the repo's code, so invariex needs
`bwrap` (bubblewrap) or `podman`/`docker` (with `INVARIEX_SANDBOX_IMAGE` set). Without one it
refuses to run that code and tells you how to fix it. On a repo you trust you can opt out
of isolation with `--allow-unsandboxed` or `INVARIEX_ALLOW_UNSANDBOXED=1`: there is then
no network or filesystem isolation. Built-in specs (`invariex check toctou`) run in-process
and need no sandbox.

## 👤 For users

```bash
uv run invariex specs                 # list built-in concurrency specs
uv run invariex check <spec>          # bounded-check one spec
uv run invariex languages             # supported languages + repro backends
uv run invariex languages --detect .  # detect a repo's languages

# Scan a repo (offline example, uses a built-in model):
uv run invariex scan . --hint "double charge on lease revoke" \
     --spec invariex.specs.lease_double_charge

uv run invariex jobs                  # resumable job list
uv run invariex report <job_id>       # re-emit SARIF + Markdown
```

For the standalone CLI (no agent in the loop), set `ANTHROPIC_API_KEY` and install
the LLM extra (`uv sync --extra llm`) so the agent drives `scan` on real code;
otherwise a deterministic offline agent checks the given `--spec`, so the whole
pipeline runs with no network. With neither a key nor `--spec`, `scan` refuses to
run: it will not report "no bugs" for code it never checked.

### Connect it to your AI agent

Invariex is an MCP server: plug it into Claude Code, Cursor, Codex, VS Code,
Gemini CLI and others. **No API key**: your agent's own model drives the hunt
through invariex's tools, and invariex still re-runs every reproduction itself
before anything counts as a finding.

```bash
claude mcp add invariex -- uvx --from invariex invariex-mcp
```

Then ask *"hunt for races in this repo with invariex"*, or run `/mcp__invariex__hunt`.

By default the server lists the 16 tools of the core prove-it loop (about 12 KB of
schema instead of 33 KB, which the client pays for on every turn). Set
`INVARIEX_MCP_TOOLS=all` to list every engine (TLA+/Z3/Lean, fault injection, crash
points, HTTP races, isolation anomalies, simulation, invariant mining), or a comma list
of tool names. Unlisted tools stay callable by name.

**Deep hunts.** Ask for *"a deep invariex hunt"* (or pass `depth: "deep"` to
`invariex_session_start`) and the session opens with a check plan: for each of the top
code files, the engines that fit what it does (HTTP handlers get simultaneous-request
races, SQL gets isolation checks, fsync/rename gets crash points and fault injection,
threads get stress and linearizability, every file gets known-bug variants and mined
invariants). Files that handle money, limits, identity or one-time values are tagged
`[SECURITY]` and come first. Use it with `INVARIEX_MCP_TOOLS=all`; the plan flags any
engine the tool profile hides. Every session, deep or not, ends with a coverage report
(in the finish output, `coverage.json` and the Markdown report) saying which planned
checks ran, so an unchecked file is reported as unchecked, not clean.

A reproduction you write counts even without a model: if you find the bug by reading
code and write a failing test, `invariex_session_finish` re-runs it like any other and
reports it as proven, with "no model" stated next to it.

Full setup for **Claude Code, Claude Desktop, Cursor, VS Code, Gemini CLI, Codex,
Windsurf, Cline, and Zed** is in [`docs/INTEGRATIONS.md`](https://github.com/sudo-py-dev/invariex/blob/main/docs/INTEGRATIONS.md).

### Using it with codehawk

[codehawk](https://github.com/sudo-py-dev/codehawk) reviews code by reading it. invariex
covers what reading cannot settle: concurrency and distributed-systems bugs, proven by a
test that fails on the unmodified code. Each scan also writes `invariex-codehawk.json`
(`{"findings": [...], "notes": [...]}`) in codehawk's findings shape (category
`concurrency`, confidence `high`, score deduction from the quality track). Merge its
`findings` into `.codehawk/findings.json`; unproven leads appear only in `notes`.

### Running untrusted code safely

A scan executes code the repo's author wrote (its tests) and code an LLM wrote after
reading it (models, harnesses, repro tests, patches). None of it is trusted, so it all
runs through `invariex.sandbox`:

- in a **throwaway copy** of the repo; your tree is never written
- **no network** (bubblewrap `--unshare-all`, or `--network none` in a container)
- **read-only** system, and your **home directory is not mounted** (no ssh keys, tokens)
- **scrubbed environment**: API keys and tokens in your shell never reach the code
- **wall-clock timeout** (process group killed), CPU/memory/file limits, capped output
- **resource budget**: the work dir may grow by `INVARIEX_SANDBOX_MAX_WORK_MB` (default 2048) before the run is killed, `/tmp` is sized by `INVARIEX_SANDBOX_TMPFS_MB` (default 256, bwrap >= 0.9), and with a user systemd (`INVARIEX_SANDBOX_CGROUP=auto|off|require`) a cgroup scope caps total memory (tmpfs included) and task count

Backends: `bwrap` (bubblewrap), `podman`/`docker` (set `INVARIEX_SANDBOX_IMAGE`). With none
available, invariex **refuses to execute** rather than falling back. To run anyway
(no isolation, scrubbed env and limits only), pass `--allow-unsandboxed` or set
`INVARIEX_ALLOW_UNSANDBOXED=1`. Runtimes found on your PATH outside the system paths
(e.g. node under `~/.local` or nvm) are mounted read-only automatically (bwrap; only
their own install folder, never the home directory, and only the program file when
that folder holds credentials). Version-manager proxies such as rustup are not: mount
their toolchain (e.g. `~/.rustup`) with `INVARIEX_SANDBOX_RO_BINDS`. The repo's
`node_modules` is mounted read-only into `/work`. Turn these off with `INVARIEX_SANDBOX_AUTO_RUNTIMES=0` and
`INVARIEX_SANDBOX_DEPS=0`; add anything else with `INVARIEX_SANDBOX_RO_BINDS`. A run
the sandbox could not start (missing program or module) is reported as `ENV_ERROR`
and never counts as a reproduction. Built-in specs are the only
Python imported in-process; agent-written modules run in the sandbox.

**Platforms.** invariex runs on Linux, macOS and Windows (CI covers all three).
bubblewrap, its seccomp filter and the cgroup scope are Linux only. On macOS and
Windows, use podman/docker (`INVARIEX_SANDBOX_IMAGE`) for isolation; with the
`--allow-unsandboxed` opt-in you get the scrubbed environment, timeouts that kill
the whole process tree, and (on macOS) rlimits, but no isolation. Reading code,
the checker and the MCP server need no sandbox at all.

Not covered: a kernel or bubblewrap escape, and a repro that needs the network (it
will fail by design).

Found a way out of the sandbox? Please report it privately: see
[SECURITY.md](https://github.com/sudo-py-dev/invariex/blob/main/SECURITY.md).

### Storage

invariex writes nothing into the repo it scans. Its files live in one per-user data folder:

| Platform | Default location |
|---|---|
| Linux and others | `$XDG_STATE_HOME/invariex`, else `~/.local/state/invariex` |
| macOS | `~/Library/Application Support/invariex` |
| Windows | `%LOCALAPPDATA%\invariex` |

`INVARIEX_HOME` overrides it. Inside: `jobs/<job_id>.json` (one file per job, written
atomically) and `repos/<name>-<hash>/` (leads, traces and reports for one scanned repo).
`INVARIEX_DB_PATH` or `--db` moves just the job directory; `--out` picks a report folder.
Folders invariex creates are `0700` and job files `0600` on POSIX systems; Windows does
not enforce these modes. There is no database server and no network setting.

- `invariex jobs` lists stored jobs.
- `invariex forget --job ID`, `--repo PATH`, or `--all --yes` deletes stored jobs, leads
  and reports.
- `invariex import-legacy [PATH]` copies jobs from an old `.invariex/state.db` (the earlier
  libSQL store). It reads the file with the standard library, leaves it untouched, and
  cannot read an encrypted file or a remote Turso database.

## 📏 Proof on real bugs

The upstream regression benchmark pins real concurrency bugs from real projects
at the revision before the fix and at the fixed revision, and scores three legs
separately per case: discovery (does the risk ranker select the bug file with no
hints), fail on old (does a verification engine flag the buggy revision), and
pass on fixed (is it clean once fixed). The suite asserts today's measured
behavior, so CI fails when capability moves in *either* direction, and legs no
engine covers yet report *uncovered*: an honest zero, not a skipped row. It runs
on every push to main and weekly
([workflow](https://github.com/sudo-py-dev/invariex/blob/main/.github/workflows/bench.yml)); the cases and their measured
provenance live in
[`benchmarks/regressions/`](https://github.com/sudo-py-dev/invariex/blob/main/benchmarks/regressions/README.md).

Read the columns as two kinds of evidence. *Fail on old* / *Pass on fixed* are static
engines: a flag is a lead, and three of those engines were written after studying
these exact bugs, so they say little about unseen code. *Repro test* is proof: a
committed test, accepted by the session prove-it gate, that fails on the buggy release
and passes on the fixed one, re-run by the benchmark. Those tests were written by an
agent that knew the upstream fix; they show the prove-it loop works on real code, not
that invariex discovers these bugs blind. Discovery still misses both aiohttp cases.

<!-- regressbench:table:start -->
| Case | Bug | Versions | Discovery | Fail on old | Pass on fixed | Repro test |
| --- | --- | --- | --- | --- | --- | --- |
| [urllib3_pool_eviction](https://github.com/urllib3/urllib3/pull/2954) | Pool eviction closed connections while requests were in progress | 1.26.15 → 1.26.16 | selected | flagged | clean | [fails old, passes fixed](https://github.com/sudo-py-dev/invariex/blob/main/benchmarks/regressions/repros/test_urllib3_pool_eviction.py) |
| [aiohttp_fileresponse_toctou](https://github.com/aio-libs/aiohttp/pull/10113) | FileResponse raced a replaced file: stat and send spanned an executor boundary | v3.11.9 → v3.11.10 | missed | flagged | clean | [fails old, passes fixed](https://github.com/sudo-py-dev/invariex/blob/main/benchmarks/regressions/repros/test_aiohttp_fileresponse_toctou.py) |
| [aiohttp_keepalive_race](https://github.com/aio-libs/aiohttp/pull/9140) | Keepalive timeout closed a connection while the next request was arriving | v3.10.5 → v3.10.6 | missed | flagged | clean | [fails old, passes fixed](https://github.com/sudo-py-dev/invariex/blob/main/benchmarks/regressions/repros/test_aiohttp_keepalive_race.py) |
| [redis_token_manager_startup](https://github.com/redis/redis-py/pull/3897) | Credential token renewal raced the event loop starting in its thread | v7.1.1 → v7.2.0 | selected | uncovered | uncovered | [fails old, passes fixed](https://github.com/sudo-py-dev/invariex/blob/main/benchmarks/regressions/repros/test_redis_token_manager_startup.py) |
<!-- regressbench:table:end -->

## 🛠 For developers

```bash
uv sync
uv run ruff format invariex tests
uv run ruff check invariex tests
uv run pytest
```

**How it works**

0. **Linearizability (no model needed)** - `run_linearizability` calls the real code from several threads at once, records each call's start, end and result, and searches for one one-at-a-time order of those calls that respects real time and explains every result. By default the spec is the code itself run sequentially, so nobody has to state an invariant: if no order exists, the history is a lead (lost update, stale or torn read, double effect). A harness defines `generate(rng)` (one `[op, args]` list per thread) and `make()` + `apply(obj, op, args)`, optionally `init`/`step` for a hand-written spec and `partition(op, args)` to check keys independently; non-Python code plugs in through a command that turns JSON plans into JSON histories. A clean run covers only the schedules that happened, and says so.
1. **Intent** - write the code's intended behavior as a state-machine model with invariants.
2. **Validate the model** - `run_differential` runs the model and the real code side by side on seeded random + boundary inputs (Python callable, or any language via a JSON-list stdin/stdout command) and reports every disagreement. Findings state `validated`, `mismatch` or `unvalidated`; a zero-mismatch run is evidence on the sampled inputs, not a proof.
3. **Check** - bounded model checking: depth-first search over (thread positions, state), visiting each distinct point once, *up to a size limit*. A violation is then re-searched cheapest-first for the schedule with the **fewest preemptions, then the fewest steps** (CHESS context bounding + TLC's shortest trace), so the lead is the easiest one to read and reproduce. If the state budget runs out first the result is `INCONCLUSIVE` (`exhausted=False`), never a clean pass, but it still states a real bound: **every schedule with at most 2 preemptions** (`--preemption-bound`) is checked exhaustively before PCT sampling. Models with retry loops (a backward `goto`) also get a **livelock** search: a cycle a weakly fair scheduler could repeat forever is reported as a `LIVELOCK` lasso (prefix, then the repeating steps). A model may declare `reachable={"name": predicate}` ("sometimes" properties, as in Antithesis); one that never holds turns a clean run into `VACUOUS` (exit 1), because the model never got where the bug lives.
4. **Triage** - a counterexample is a *lead*, not a bug (misread → revise the model; real → candidate). Every distinct counterexample per target is kept and triaged on its own (up to `INVARIEX_MAX_LEADS`, default 5); each model revision is logged with its reason and counts against a budget (`INVARIEX_MAX_REVISIONS`, default 5), after which the agent must stop and report.
5. **Prove** - write a deterministic test that reproduces it. No test, no finding: the orchestrator re-runs the reproduction command itself (3 runs by default, `INVARIEX_REPRO_RUNS`) and accepts it only if it fails identically every time on the unmodified code. The failure must be a test failure (not a syntax or collection error, not a bare exit code), and a Python test must import or name repo code; an inline `sh -c` or `python -c` command is rejected. Other languages are accepted with a "use of repo code not checked" note. A model-only counterexample is listed as an unproven lead, never a finding.
6. **Fix** - propose a minimal patch. The orchestrator applies it to a throwaway copy of the repo (your tree is never touched), rejects it if it edits the reproduction test, and requires the reproduction to flip from fail to pass (and the fixed model to pass the check, if given). Only a verified patch is attached to the finding; otherwise the report says the fix is unverified.

**Writing a model.** A `ConcurrencyModel` is a state dict, a list of ops and an invariant. Beyond identical threads it supports `programs` (a different op list per thread), `faults` (environment events such as a dropped message, disk error or leader change that may fire between any two steps, each at most `limit` times), `max_crashes` with `recovery` and `on_crash` (a thread halts at any point, then runs the recovery program), and ops that return `(state, goto)` for retry loops and early exits. Built-in examples of failure-path bugs: `fsync_retry`, `stale_leader_revoke`, `crash_recovery_lock`.

**Project layout**

```text
invariex/
  config.py        env-driven Settings + DbConfig (local / remote / replica)
  models.py        Job, Candidate, Finding, Severity, ImpactClass, Phase
  serialize.py     domain <-> JSON wire format
  store.py         resumable job store, one JSON file per job
  checker.py       dependency-free bounded interleaving enumerator: symmetry reduction,
                   minimal (fewest-preemption) traces, preemption bounding, PCT,
                   weak-fairness livelock search, `reachable` vacuity properties
  differential.py  model-vs-code differential testing (seeded, Python or any-language)
  linearizability.py  record concurrent histories of real code, check them (Wing-Gong/Lowe)
  orchestrator.py  drives the loop; owns the job record
  agent/           tool-use agent: base protocol, LLM loop, offline agent
  tools/           read_file, grep, write_lean, lean_build, run_check,
                   write_test, run_test, write_patch
  report/          sarif.py + markdown.py
  specs/           runnable corpus (lost_update, lease_double_charge,
                   toctou, bank_overdraft)
  languages.py     language registry + repro backends + repo detection
  mcp/             zero-dependency stdio JSON-RPC MCP server
  cli.py           scan / check / specs / languages / jobs / report / mcp
```

The checker is language-agnostic, so adding a concurrency pattern is just a new
`ConcurrencyModel` in `invariex/specs/`. Run it with `uv run invariex check <name>`.

## License

[Apache-2.0](LICENSE).
