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

A ranking miss is therefore distinguishable from a verification failure. Cases whose
bug class no engine covers yet carry `verification.engine: null` and score *uncovered*:
an honest zero, not a skipped row.

## Fetching and honesty

Trees are fetched as tarballs from the pinned upstream repository into `.cache`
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
