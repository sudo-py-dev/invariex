# Upstream regression benchmark

Real bugs from real projects, pinned at the revision before the fix and at the fixed
revision. `python -m invariex.regressbench` prints one row per leg and exits 1 when an
observed outcome differs from the manifest's expectation, so the suite notices when
capability moves in either direction.

## What is scored (separately, per case)

1. **discovery** - `find_targets` ranks the pre-fix tree with no file hints. A case is
   *selected* when a bug file ranks inside the scan budget (default 5, the
   orchestrator's auto-target budget). Ranks and scores of both revisions are printed;
   identical scores on both sides mean the ranker cannot tell the buggy tree from the
   fixed one.
2. **fail on old** - the case's verification engine flags the pre-fix revision.
3. **pass on fixed** - the same check is clean on the fixed revision.
4. **repro on old / repro on fixed** - the case's committed reproduction test
   (`repros/`) is run against both trees: it must fail on the pre-fix revision and pass
   on the fixed one. This is the prove-it gate's evidence, made re-runnable. The tests
   import third-party packages from the `bench` dependency group
   (`uv sync --group bench`); when one is missing the leg is *skipped*, not scored.
   `--no-repro` runs the static legs only.

The static legs (2, 3) and the repro legs (4) measure different things. A static
engine flagging a file is a lead; a repro that fails on old and passes on fixed is a
proven bug. The repro tests were written in Dec 2026 by an agent driving invariex over
MCP *with knowledge of the upstream fix*, and each was accepted by the session's
prove-it gate (three identical failing runs). They show the gate and the reproduction
techniques work on real upstream code; they are not evidence of blind discovery.

A ranking miss is therefore distinguishable from a verification failure. Cases whose
bug class no engine covers yet carry `verification.engine: null` and score *uncovered*:
an honest zero, not a skipped row.

## Fetching and honesty

Trees are fetched as tarballs from the pinned upstream repository (falling back to a
shallow `git clone` of the pinned tag when the tarball host is unreachable) into `.cache`
(not committed), never vendored: the discovery leg needs the whole repo, and the
pinned references keep the source auditable. Offline with no cache, a case is
*skipped*, never counted as a pass; `--require-network` turns skips into failures.
Local fixtures (`pre.path` / `fixed.path`) keep the unit tests network-free.

## Current cases

- `urllib3_pool_eviction` (urllib3 1.26.15 -> 1.26.16, PR #2954): pool eviction closed
  connections while requests were in progress. Today: discovery *missed*
  (connectionpool.py rank 6, poolmanager.py rank 8, budget 5, identical scores on both
  revisions) and verification *uncovered*: the bug is a cross-file resource lifecycle
  (a container in poolmanager.py disposes pools whose connections are in use by code in
  connectionpool.py), which no current engine models. This case is the roadmap made
  measurable: cross-file resource-ownership tracking should flip discovery first, then
  an engine that models eviction versus in-flight use flips verification.

## Adding a case

Pin `pre` and `fixed` revisions, name the files the fix touched, set the expected
outcomes to what the tools do today, and link the upstream fix. Review the upstream
diff first: the benchmark is only as honest as its pins.
