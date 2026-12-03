# Changelog

Every release is a git tag, a PyPI version and an entry here.
Versions follow semver: patch for fixes, minor for features, major for breaking changes.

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
