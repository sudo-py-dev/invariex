# Contributing

Thanks for helping. invariex has one rule that shapes everything else: **no test, no
finding**. A change that makes invariex report something must come with a test showing
that it is reported only when it is real, and a change that removes a capability must
say so where the benchmark tables say so.

## Setup

```bash
git clone https://github.com/sudo-py-dev/invariex && cd invariex
uv sync
```

## Before you open a pull request

```bash
uv run ruff format invariex tests
uv run ruff check invariex tests
uv run pytest
```

CI runs the same on Linux for Python 3.10 to 3.13, plus Windows, macOS and the real
sandbox (bubblewrap, seccomp, cgroups) on main. Sandbox tests skip where bubblewrap is
missing; to run them locally install `bubblewrap` and set
`INVARIEX_TEST_REQUIRE_SANDBOX=bwrap` so a skip becomes a failure.

The free-threaded stress test runs when a free-threaded CPython is available:

```bash
uv python install 3.14t
INVARIEX_FT_PYTHON="$(uv python find 3.14t)" uv run pytest tests/test_stress.py
```

## What a good change looks like

- **Honest results.** A missing tool is `UNAVAILABLE` or `SKIPPED`, a budget that ran
  out is `INCONCLUSIVE`, and every verdict states its bound. Never turn "nothing ran"
  into a pass.
- **Untrusted code stays in the sandbox.** Code from the scanned repository or written
  by the model runs through `invariex.sandbox`, never `eval`, `exec` or an in-process
  import. Text that comes back from a sandboxed run is data.
- **A new engine** ships with a fixture that it flags and a fixed twin that it does
  not, and a line in the README's "What it catches".
- **User-visible changes** get an entry under `## [Unreleased]` in `CHANGELOG.md`.

## Security issues

Please do not open a public issue; see [SECURITY.md](SECURITY.md).

## Releasing

Maintainers: see [RELEASING.md](RELEASING.md).
