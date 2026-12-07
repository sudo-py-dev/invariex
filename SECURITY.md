# Security policy

invariex runs code it does not trust: a repository's own tests, and models, harnesses,
reproduction tests and patches written by an LLM that read that repository. Its sandbox
is therefore a security boundary, and a way around it is a vulnerability.

## Reporting a vulnerability

Please report privately through GitHub:
**[Report a vulnerability](https://github.com/sudo-py-dev/invariex/security/advisories/new)**
(the repository's *Security* tab, *Report a vulnerability*). Do not open a public issue.

Include the invariex version (`invariex --version`), the platform and sandbox backend
(`bwrap`, `podman` or `docker`), and the smallest repository or input that shows the
problem. You should get a first reply within 7 days. Fixes ship as a patch release with
a GitHub security advisory and a CHANGELOG entry that credits the reporter, unless you
ask not to be named.

## Supported versions

Only the latest release gets security fixes. invariex is alpha: upgrade with
`pip install -U invariex` (or `uv tool upgrade invariex`, `pipx upgrade invariex`).

## In scope

- Code run by invariex reaching outside its sandbox: the host filesystem beyond the
  throwaway copy and the read-only system mounts, the network, the user's home
  directory, or environment variables the sandbox scrubs (API keys, tokens).
- Code from a scanned repository, a tool result, or an MCP client making invariex
  execute code on the host outside the sandbox. Built-in specs are the only Python
  imported in-process; anything else that is, is a bug.
- invariex running code without isolation when no backend is available and neither
  `--allow-unsandboxed` nor `INVARIEX_ALLOW_UNSANDBOXED=1` was given.
- Path traversal: a tool reading or writing outside the repository it was given.
- A finding reported as proven when its reproduction did not fail on the unmodified
  code (the prove-it gate is the product's integrity guarantee).

## Out of scope

- Anything under `--allow-unsandboxed` / `INVARIEX_ALLOW_UNSANDBOXED=1`: that opt-in
  removes filesystem and network isolation by design.
- Kernel, bubblewrap, podman or docker escapes. Report those upstream.
- Resource exhaustion inside the configured limits (timeout, memory, disk budget).
- A reproduction that needs the network failing: that is the sandbox working.

## Release integrity

Releases are built and published from a tagged commit by
[`release.yml`](.github/workflows/release.yml) with PyPI trusted publishing (no stored
token) and PEP 740 attestations; every action in the workflows is pinned to a commit SHA.
