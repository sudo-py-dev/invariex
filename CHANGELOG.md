# Changelog

Every release is a git tag, a PyPI version and an entry here.
Versions follow semver: patch for fixes, minor for features, major for breaking changes.

## [Unreleased]

### Added

- New target signal `unguarded-check-act`: in files that use threads, a test on shared state (`k in D`, `D.get(k) is None`, `len(D) >= n`, or a same-file helper that tests it) followed by a change to the same state (`D[k] = v`, `add`, `append`, `pop`, or a helper) with no lock held across both. It is a lead for review, not proof.

## [0.2.0] - 2026-12-07

Breaking while pre-1.0: job state moved out of the repo and off libSQL, and the `libsql`
dependency and its settings are gone (see Changed). Everything else is additive or a fix.

### Changed
- Nothing is written into the scanned repo any more. Job files, leads, traces and reports
  go to a per-user data folder (`INVARIEX_HOME`, else `$XDG_STATE_HOME/invariex` or
  `~/.local/state/invariex`, macOS `~/Library/Application Support/invariex`, Windows
  `%LOCALAPPDATA%\invariex`), created `0700`. Leads and reports for a repo sit in
  `repos/<name>-<hash>`. The default report folder for `scan` and `report` moved there;
  `--out` still works. Existing `<repo>/.invariex` folders are left where they are.
- Job state is one JSON file per job (`<job_id>.json`) instead of a libSQL database. A
  write goes to a temporary file and is renamed into place; files are `0600` and the
  directory `0700` (POSIX). Removed: the `libsql` dependency, the `TURSO_DATABASE_URL`,
  `TURSO_AUTH_TOKEN`, `INVARIEX_DB_SYNC`, `INVARIEX_DB_ENCRYPTION_KEY` and
  `INVARIEX_DB_PATH` settings and the `--db` flag. Job files live in the data folder
  (`INVARIEX_HOME` moves it). Job ids must match `[A-Za-z0-9_-]{1,64}`. Jobs saved in an
  old `state.db` are not read.

### Added
- `invariex forget` (`--job ID`, `--repo PATH`, `--all --yes`) deletes stored jobs, leads
  and reports.
- Deep hunts: `invariex_session_start` with `depth: "deep"` plans, for each of the top
  code files, the engines that fit it (HTTP request races, isolation, crash points,
  fault injection, stress, linearizability, simulation, known-bug variants, mined
  invariants), puts files that handle money, limits or identity first, and flags
  engines the tool profile hides.
- Coverage report: every session ends with which planned checks ran, which ran without
  naming the file, and which did not, plus runs that ended in `ENV_ERROR`. It is in the
  finish output, in `coverage.json`, and appended to the Markdown report. A file with
  checks not run is reported as unchecked, not clean. It is built from the agent's own
  tool-call log, so it records effort, not proof. A target counts as checked only when a
  call that completed names the file exactly (a path, a file name or a dotted module); an
  engine that ran only on other files is "ran elsewhere", listed but not counted, and
  errored or ENV_ERROR calls count as nothing.
- `unsynchronized-rmw` target signal (Python): a read-modify-write on a module global
  (`count += 1`, `total = total + x`, `D[k] += 1`) or an instance field (`self.n += 1`)
  that code running on a thread performs without a lock. Threads come from
  `Thread(target=...)`, a `Thread` subclass's `run`, `submit`, `pool.map`,
  `asyncio.to_thread` and `run_in_executor`; same-file helpers are followed. It is
  reported only when two threads can run it (started in a loop, more than once, or
  another writer exists). Before, a counter with no lock anywhere was silent, since
  `lock-discipline` needs a lock to compare against. Same file only; a lock taken by a
  caller in another module is not seen; a lead to confirm, not a proof.
- `lazy-init` target signal (Python): a value created on first use with no lock
  (`if _c is None: _c = make()` after `global _c`, `if cls._inst is None: cls._inst =
  cls()`, `if self._conn is None: self._conn = connect()`), in a file that uses threads.
  Correct double-checked locking (`with lock:` or `acquire()` around a second test) and
  flag or counter assignments are not reported. Low weight: many hits are harmless
  idempotent setup (a logger, defaults), so it ranks a file, it does not prove a bug.
- `run_stress` free-threaded mode (`free_threaded=true`): Python tests run on a
  free-threaded CPython (3.13t+, PEP 703) with the GIL forced off, so threads truly run
  in parallel. The baseline runs the same interpreter with the GIL forced on, so
  "passes with the GIL, fails without it" is reported as a lead. Found via
  `INVARIEX_FT_PYTHON`, the running interpreter, or `python3.Nt` on PATH; without one
  the result is `UNAVAILABLE`, never a pass.
- `security` workflow: zizmor audits the workflows and pip-audit checks every locked
  dependency, on each PR and weekly. Dependabot keeps actions and `uv.lock` current.
- `SECURITY.md` (private reporting, threat model, what the sandbox does not cover) and
  `CONTRIBUTING.md`.

### Fixed
- Mining history no longer runs a program named in the scanned repo's git config for
  signature checks (`log.showSignature` with `gpg.program`); the gpg programs and
  `core.gitProxy` are now forced off too.
- Leads, traces, reports and `coverage.json` are written `0600` in `0700` folders. Before,
  only job files were private, so a data folder that already existed left them readable
  by other users.
- `forget --job` also deletes that job's report folder and works on an unreadable job
  file; `forget --all --yes` also removes unreadable job files and leftover temp files.
- Reports written to an explicit `--out` folder are now `0600`, and the folders invariex
  creates for them `0700`, like the rest of its output. Another user or a container running
  under a different uid can no longer read them; change the mode afterwards if you share them.
- Markdown reports escape `&`, so model text cannot write an HTML entity such as `&lt;`.
- The Markdown report treats a carriage return as a line break, so model text such as
  `"ok\r# Heading"` can no longer start a heading.
- The prove-it gate no longer accepts any command that exits non-zero. A scan now rejects
  a reproduction that is an inline command (`sh -c "exit 1"`, `python3 -c "assert False"`),
  a Python test that imports or names no file of the repo, a run that fails with a syntax,
  compile or collection error, and a non-zero exit with no failure message. Tests in other
  languages and whole-suite runners (`go test`, `cargo test`) cannot be read, so they are
  reported as "use of repo code not checked", not as linked. This checks that the test
  touches the repo; it does not prove the bug is the one claimed. Only `verify_fix`
  (the fix flips fail to pass) shows that. `verify_repro` keeps its old behavior unless
  called with `strict=True`, except that a syntax error is always rejected.
- The sandboxed runner no longer lets the scanned repo replace its own modules. The child
  ran `python3 -c` with the repo first on `sys.path`, so a repo with an `invariex/` folder
  or a `json.py` broke the run ("No module named invariex.differential") and could change
  what it reported. The repo is now taken off the path, `invariex` is imported first, and
  the repo is added last, so repo models and helpers still load by name.
- The Markdown report no longer renders model-written text as Markdown or HTML. Finding
  and lead text comes from an LLM that has read an untrusted repo, so it could carry an
  image whose URL leaks data when the report is viewed, raw HTML, a `javascript:` link,
  a backtick that closes a code span, or a newline that starts a heading. Target,
  description, paths, notes and the repro command are now escaped (`report/safe.py`),
  and the reproduce block uses a fence the command cannot close. SARIF and the
  CodeHawk JSON are not changed in this entry.
- Git calls on a scanned directory no longer run programs named in that directory's own
  git config. `mine_history` ran `git show` with the repo's `.git/config` in force, so a
  `diff.<driver>.textconv` entry could run a command on the host. Every git call on
  analyzed code now goes through `invariex.gitsafe`: no text converter or external diff,
  filesystem monitor, hooks, pager or ssh command, and no user or system git config.
- A reproduction that runs on the host now runs in the sandbox on the first try.
  Runtimes on PATH outside the system dirs (node under `~/.local` or nvm) are mounted
  read-only: the install folder when it is a toolchain with no credentials, else only
  the program. The repo's `node_modules` is mounted read-only into `/work` (the copy
  leaves it out). Before, such tests died with `node: not found` or
  `Cannot find module`. Version-manager proxies (rustup, pyenv/asdf shims) are not
  mounted: without their toolchain home, rustup tries to download one.
- Tests and docs call `python3`, not `python`, which most Linux systems do not ship.
- A run the sandbox could not start (exit 126/127, a missing program, Node or Python
  module, or shared library) is reported as `ENV_ERROR` by `run_test` and rejected by
  the finish gate. Before, `Cannot find module` (exit 1) looked like a failing test
  and could have become a finding.
- `run_test` and the finish gate accept a runner given as a path in the repo
  (`./scripts/run.sh`), instead of reporting it as not installed.
- `invariex_session_start` says which runtimes and dependencies a test will find in
  the sandbox, and which host programs it will not, before any test is written.
- Security: on Python 3.10.0-3.10.11 (no PEP 706 tar filters) the regression
  benchmark extracted downloaded tarballs with a bare `extractall`, which follows `../`
  paths, absolute paths and links out of the cache. Members are now validated and only
  regular files and directories are extracted.
- Security: mined invariant candidates were evaluated with `eval`. They are now compiled
  by a strict AST interpreter that accepts only the comparison shapes the miner emits,
  so an `expr` returned from a sandboxed run can never execute code on the host.
- Invariant mining crashed with `NameError` on fields that held NaN or infinity; such
  fields now get no candidate.
- The LLM agent loop sent the model JSON sliced mid-token when a tool result was over
  8 KB, and crashed on tool data that is not JSON-serializable (sets, paths) or on an
  unexpected tool exception. Results are now always valid JSON within the limit, and a
  failing tool is reported to the model instead of ending the scan.
- A failed libSQL sync with a remote database was silently ignored; it now warns that
  job state stays local until the next successful sync.
- The default model is now `claude-opus-5-5` (override with `INVARIEX_MODEL`).

### Changed
- Every GitHub Action is pinned to a commit SHA, checkouts no longer persist the token,
  and the release workflow starts from no permissions, grants each job only what it
  needs, and never restores a build cache.
- Ruff now also enforces the flake8-bandit (`S`), async, and comprehension rule sets.

## [0.1.0] - 2026-12-03

First public release.

- The prove-it pipeline: scan a repo, model its intent, bounded-check the model,
  and report only findings proven by a real failing test. No test, no finding.
- Bounded checker with minimal counterexample traces, preemption bounding,
  symmetry reduction, deadlock and livelock detection, and reachable-property
  checks that report a hollow model as VACUOUS.
- Linearizability checking with no invariant written at all, plus optional
  TLA+/Z3/Lean backends that degrade gracefully when absent.
- Static verification engines: async check-then-act, lock discipline, eviction
  while in use, stale futures, and filesystem TOCTOU.
- MCP server for Claude Code, Cursor, Codex, VS Code, Gemini CLI and others,
  with a default core tool profile and `INVARIEX_MCP_TOOLS=all` for every engine.
- Sandboxed execution of untrusted code (bubblewrap or containers), refusing to
  run strangers' code without isolation.
- Upstream regression benchmark: 4 real concurrency bugs (urllib3, redis-py,
  aiohttp x2), each with a committed repro test that fails on the pre-fix tree
  and passes on the fixed one.
- Job state in libSQL/Turso (local file, remote, or embedded replica), SARIF and
  Markdown reporting, and codehawk findings integration.
