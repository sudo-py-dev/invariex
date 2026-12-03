"""Upstream regression benchmark: real bugs, pinned revisions, three separate scores.

Each case in ``benchmarks/regressions/manifest.json`` pins an upstream project at the
revision just before a real concurrency fix and at the fixed revision, and names the
files the fix touched. Three legs are scored separately, so a ranking miss is
distinguishable from a verification failure:

* **discovery** - ``find_targets`` runs on the pre-fix tree with no file hints. A case
  is *selected* when a bug file ranks inside the scan budget (default 5, the
  orchestrator's ``max_targets``). The ranks and scores of both revisions are printed:
  a ranker that gives the buggy and the fixed tree identical scores cannot tell them
  apart, and the table says so.
* **fail on old** - the case's verification engine flags the pre-fix revision.
* **pass on fixed** - the same check is clean on the fixed revision.

Cases whose bug class no current engine covers carry ``verification.engine: null``
and score *uncovered*: an honest zero, not a skipped row. Each case asserts its
expected outcomes, so the suite fails (and says CHANGED) when capability moves in
either direction, exactly like the recall benchmark's known-gaps section.

Upstream trees are fetched as tarballs into ``benchmarks/regressions/.cache`` (not
vendored: the discovery leg needs the whole repo, and the pinned references keep the
source auditable). With no network and no cache the case is *skipped*, never a pass.
``--require-network`` turns skips into failures. Cases may instead pin local
directories (``pre.path`` / ``fixed.path``), which is how the test suite runs with no
network.
"""

from __future__ import annotations

import io
import json
import tarfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "benchmarks" / "regressions"
CACHE = ROOT / ".cache"


@dataclass
class Leg:
    name: str
    expected: str
    observed: str
    detail: str = ""

    @property
    def as_expected(self) -> bool:
        return self.observed == self.expected


@dataclass
class CaseResult:
    id: str
    legs: list[Leg] = field(default_factory=list)
    skipped: str = ""

    @property
    def as_expected(self) -> bool:
        return not self.skipped and all(leg.as_expected for leg in self.legs)


def _case_dir(case: dict, which: str, cache: Path) -> Path:
    """The extracted tree for one side of a case, fetching it if needed."""
    side = case[which]
    if "path" in side:  # local fixture, used by tests and offline development
        p = Path(side["path"])
        if not p.is_dir():
            raise FileNotFoundError(f"local fixture {p} is missing")
        return p
    ref = side["ref"]
    dest = cache / case["id"] / ref
    if dest.is_dir():
        return dest
    url = case["upstream"].rstrip("/").replace("github.com", "codeload.github.com")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(f"{url}/tar.gz/{ref}", timeout=60) as r:
        blob = r.read()
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
        try:
            tf.extractall(dest, filter="data")
        except TypeError:  # extraction filters need Python >= 3.10.12
            tf.extractall(dest)
    # codeload tarballs carry one top-level directory; flatten it away.
    top = [p for p in dest.iterdir()]
    if len(top) == 1 and top[0].is_dir():
        for child in top[0].iterdir():
            child.rename(dest / child.name)
        top[0].rmdir()
    return dest


def _rank(tree: Path, bug_files: list[str], limit: int) -> list[tuple[str, int, int]]:
    """(bug file, 1-based rank, score); rank 0 means not ranked at all."""
    from .targets import find_targets

    ranked = find_targets(str(tree), limit=limit, include_tests=False)
    out = []
    for bf in bug_files:
        hit = [(i + 1, t) for i, t in enumerate(ranked) if str(t.path).endswith(bf)]
        out.append((bf, hit[0][0], hit[0][1].score) if hit else (bf, 0, 0))
    return out


def run_case(case: dict, cache: Path = CACHE, limit: int = 50) -> CaseResult:
    res = CaseResult(case["id"])
    budget = int(case.get("budget", 5))
    exp = case.get("expected", {})
    try:
        pre = _case_dir(case, "pre", cache)
        fixed = _case_dir(case, "fixed", cache)
    except (OSError, urllib.error.URLError) as e:
        res.skipped = f"tree unavailable: {e}"
        return res

    pre_ranks = _rank(pre, case["bug_files"], limit)
    fixed_ranks = _rank(fixed, case["bug_files"], limit)
    best_pre = min(r for _, r, _ in pre_ranks) if pre_ranks else 0
    selected = bool(best_pre) and best_pre <= budget
    same_scores = sorted(s for _, _, s in pre_ranks) == sorted(s for _, _, s in fixed_ranks)
    detail = "; ".join(
        f"{Path(bf).name} rank {r or 'unranked'} (pre) / {fr or 'unranked'} (fixed)"
        for (bf, r, _), (_, fr, _) in zip(pre_ranks, fixed_ranks, strict=True)
    )
    if same_scores:
        detail += "; identical scores on both revisions, the ranker cannot tell them apart"
    res.legs.append(
        Leg(
            "discovery",
            "selected" if exp.get("selected_in_budget", True) else "missed",
            "selected" if selected else "missed",
            detail,
        )
    )

    ver = case.get("verification", {})
    engine = ver.get("engine")
    if engine is None:
        res.legs.append(
            Leg(
                "verification",
                ver.get("status", "uncovered"),
                "uncovered",
                ver.get("note", "no engine covers this bug class yet"),
            )
        )
    else:
        res.legs.extend(_verify(engine, case, pre, fixed))
    return res


def _verify(engine: str, case: dict, pre: Path, fixed: Path) -> list[Leg]:
    """Run an engine over the bug files of both revisions: fail on old, clean on fixed."""
    from .asynccheck import analyze_python
    from .eviction import analyze_source as analyze_eviction
    from .fstoctou import analyze_source as analyze_fstoctou
    from .lockdiscipline import analyze_source
    from .stalefuture import analyze_source as analyze_stalefuture

    analyzers = {
        "lockdiscipline": analyze_source,
        "asynccheck": analyze_python,
        "eviction": analyze_eviction,
        "stalefuture": analyze_stalefuture,
        "fstoctou": analyze_fstoctou,
    }
    if engine not in analyzers:
        return [Leg("fail on old", "", "skipped", f"engine {engine!r} not wired here")]
    check = analyzers[engine]
    exp = case.get("expected", {})

    def flagged(tree: Path) -> bool:
        return any(
            check((tree / bf).read_text(encoding="utf-8"))
            for bf in case["bug_files"]
            if (tree / bf).is_file()
        )

    old_hit = flagged(pre)
    fixed_hit = flagged(fixed)
    return [
        Leg(
            "fail on old",
            "flagged" if exp.get("fail_on_old", True) else "clean",
            "flagged" if old_hit else "clean",
        ),
        Leg(
            "pass on fixed",
            "clean" if exp.get("pass_on_fixed", True) else "flagged",
            "flagged" if fixed_hit else "clean",
        ),
    ]


def run_all(root: Path = ROOT, cache: Path = CACHE) -> list[CaseResult]:
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))["cases"]
    return [run_case(c, cache) for c in manifest]


def format_table(results: list[CaseResult]) -> str:
    rows = [f"{'case':<28} {'leg':<13} {'expected':<11} {'observed':<11} status"]
    for r in results:
        if r.skipped:
            rows.append(f"{r.id:<28} {'-':<13} {'-':<11} {'skipped':<11} {r.skipped}")
            continue
        for leg in r.legs:
            status = "as expected" if leg.as_expected else "CHANGED"
            rows.append(f"{r.id:<28} {leg.name:<13} {leg.expected:<11} {leg.observed:<11} {status}")
            if leg.detail:
                rows.append(f"{'':<28} {leg.detail}")
    return "\n".join(rows)


def format_readme_table(manifest: dict) -> str:
    """Markdown table of the cases, generated from the manifest alone.

    Network-free on purpose: a test regenerates this and compares it against the
    block in the README, so the published table can never drift from the
    asserted expectations. A case reports what the benchmark asserts today,
    including honest misses and uncovered verification legs.
    """
    lines = [
        "| Case | Bug | Versions | Discovery | Fail on old | Pass on fixed |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for c in manifest["cases"]:
        exp = c.get("expected", {})
        discovery = "selected" if exp.get("selected_in_budget", True) else "missed"
        if c.get("verification", {}).get("engine") is None:
            fail_old = pass_fixed = "uncovered"
        else:
            fail_old = "flagged" if exp.get("fail_on_old", True) else "clean"
            pass_fixed = "clean" if exp.get("pass_on_fixed", True) else "flagged"
        pre = c.get("pre", {}).get("ref", "?")
        fixed = c.get("fixed", {}).get("ref", "?")
        lines.append(
            f"| [{c['id']}]({c['fix_pr']}) | {c['title']} | {pre} → {fixed} "
            f"| {discovery} | {fail_old} | {pass_fixed} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover
    import argparse

    p = argparse.ArgumentParser(description="upstream regression benchmark")
    p.add_argument("--require-network", action="store_true", help="fail when a case is skipped")
    p.add_argument(
        "--readme-table",
        action="store_true",
        help="print the README markdown table from the manifest and exit (network-free)",
    )
    args = p.parse_args(argv)
    if args.readme_table:
        manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
        print(format_readme_table(manifest))
        return 0
    results = run_all()
    print(format_table(results))
    changed = [r.id for r in results if not r.skipped and not r.as_expected]
    skipped = [r.id for r in results if r.skipped]
    if changed:
        print()
        print("CHANGED: " + ", ".join(changed))
        print(
            "capability moved: update the expected outcomes, or promote an engine "
            "covered case by wiring its verification legs."
        )
    if skipped and args.require_network:
        print("skipped with --require-network: " + ", ".join(skipped))
        return 1
    return 1 if changed else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
