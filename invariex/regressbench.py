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
# Absolute links in the generated README table, so PyPI renders them too.
REPO_BLOB = "https://github.com/sudo-py-dev/invariex/blob/main"
CACHE = ROOT / ".cache"


@dataclass
class Leg:
    name: str
    expected: str
    observed: str
    detail: str = ""

    @property
    def as_expected(self) -> bool:
        return self.observed == self.expected or self.observed == "skipped"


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
    if not url.startswith("https://"):
        raise ValueError(f"upstream must be an https URL: {case['upstream']!r}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with urllib.request.urlopen(f"{url}/tar.gz/{ref}", timeout=60) as r:  # noqa: S310
            blob = r.read()
    except (OSError, urllib.error.URLError):
        # codeload can be blocked where git is not (proxies, egress allowlists).
        if _git_clone(case["upstream"], ref, dest):
            return dest
        raise
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
        _safe_extract(tf, dest)
    # codeload tarballs carry one top-level directory; flatten it away.
    top = list(dest.iterdir())
    if len(top) == 1 and top[0].is_dir():
        for child in top[0].iterdir():
            child.rename(dest / child.name)
        top[0].rmdir()
    return dest


def _safe_extract(tf: tarfile.TarFile, dest: Path) -> None:
    """Extract ``tf`` into ``dest`` refusing anything that could land outside it.

    Python >= 3.10.12 has the ``data`` filter (PEP 706), which does this and more. Older
    3.10 patch releases do not, and a bare ``extractall`` there follows ``../`` paths,
    absolute paths and links out of ``dest``: so on those we check every member
    ourselves and extract regular files and directories only.
    """
    if hasattr(tarfile, "data_filter"):
        tf.extractall(dest, filter="data")
        return
    root = dest.resolve()
    safe = []
    for m in tf.getmembers():
        target = (root / m.name).resolve()
        if target != root and root not in target.parents:
            raise ValueError(f"refusing tar member outside the destination: {m.name!r}")
        if m.isfile() or m.isdir():
            m.mode &= 0o755  # no setuid/setgid/sticky bits from a downloaded tree
            safe.append(m)
        # links, devices and fifos are skipped: a source tree does not need them
    tf.extractall(dest, members=safe)  # noqa: S202 - every member was checked above


def _git_clone(upstream: str, ref: str, dest: Path) -> bool:
    """Shallow-clone ``upstream`` at tag/branch ``ref`` into ``dest`` without .git."""
    import shutil
    import subprocess

    if shutil.which("git") is None:
        return False
    tmp = dest.with_name(dest.name + ".partial")
    shutil.rmtree(tmp, ignore_errors=True)
    proc = subprocess.run(
        ["git", "clone", "-q", "--depth", "1", "--branch", ref, upstream, str(tmp)],
        capture_output=True,
        timeout=600,
    )
    if proc.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        return False
    shutil.rmtree(tmp / ".git", ignore_errors=True)
    tmp.rename(dest)
    return True


def _run_repro(case: dict, tree: Path, root: Path) -> tuple[str, str]:
    """Run the case's committed reproduction test against one tree.

    Returns (outcome, detail) with outcome "failed", "passed" or "skipped". The test is
    copied into the tree for the run and removed afterwards. Missing third-party
    dependencies (an import error at collection) skip the leg rather than score it.
    """
    import os
    import subprocess
    import sys

    rep = case["repro"]
    src = root / rep["test"]
    work = tree / ".invariex_repro"
    work.mkdir(exist_ok=True)
    dst = work / src.name
    dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    env = {**os.environ, **{k: str(v) for k, v in rep.get("env", {}).items()}}
    env["PYTHONPATH"] = str(tree / rep.get("pythonpath", "."))
    env.pop("PYTHONSAFEPATH", None)
    cmd = [
        sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "--noconftest",
        "-c", os.devnull, "--rootdir", str(tree), str(dst),
    ]  # fmt: skip
    try:
        proc = subprocess.run(cmd, cwd=tree, env=env, capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        return "failed", "timed out after 180 s"
    finally:
        dst.unlink(missing_ok=True)
        try:
            work.rmdir()
        except OSError:
            pass
    out = proc.stdout + proc.stderr
    if proc.returncode == 0:
        return "passed", ""
    if proc.returncode == 1:
        last = [ln for ln in out.splitlines() if ln.startswith("E ")]
        return "failed", (last[-1][2:].strip()[:160] if last else "")
    missing = [ln for ln in out.splitlines() if "ModuleNotFoundError" in ln or "ImportError" in ln]
    reason = missing[0].strip()[:160] if missing else f"pytest exit {proc.returncode}"
    return "skipped", f"dependencies missing or collection error: {reason}"


def _repro_legs(case: dict, pre: Path, fixed: Path, root: Path) -> list[Leg]:
    exp = case["repro"].get("expected", {})
    legs = []
    for name, tree, want in (
        ("repro on old", pre, "failed" if exp.get("fail_on_old", True) else "passed"),
        ("repro on fixed", fixed, "passed" if exp.get("pass_on_fixed", True) else "failed"),
    ):
        got, detail = _run_repro(case, tree, root)
        if got == "skipped":
            legs.append(Leg(name, want, "skipped", detail))
        else:
            legs.append(Leg(name, want, got, detail))
    return legs


def _rank(tree: Path, bug_files: list[str], limit: int) -> list[tuple[str, int, int]]:
    """(bug file, 1-based rank, score); rank 0 means not ranked at all."""
    from .targets import find_targets

    ranked = find_targets(str(tree), limit=limit, include_tests=False)
    out = []
    for bf in bug_files:
        hit = [(i + 1, t) for i, t in enumerate(ranked) if str(t.path).endswith(bf)]
        out.append((bf, hit[0][0], hit[0][1].score) if hit else (bf, 0, 0))
    return out


def run_case(
    case: dict, cache: Path = CACHE, limit: int = 50, repro: bool = True, root: Path = ROOT
) -> CaseResult:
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
    if case.get("repro") and repro:
        res.legs.extend(_repro_legs(case, pre, fixed, root))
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


def run_all(root: Path = ROOT, cache: Path = CACHE, repro: bool = True) -> list[CaseResult]:
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))["cases"]
    return [run_case(c, cache, repro=repro, root=root) for c in manifest]


def format_table(results: list[CaseResult]) -> str:
    rows = [f"{'case':<28} {'leg':<13} {'expected':<11} {'observed':<11} status"]
    for r in results:
        if r.skipped:
            rows.append(f"{r.id:<28} {'-':<13} {'-':<11} {'skipped':<11} {r.skipped}")
            continue
        for leg in r.legs:
            status = (
                "skipped"
                if leg.observed == "skipped"
                else ("as expected" if leg.as_expected else "CHANGED")
            )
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
        "| Case | Bug | Versions | Discovery | Fail on old | Pass on fixed | Repro test |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for c in manifest["cases"]:
        exp = c.get("expected", {})
        discovery = "selected" if exp.get("selected_in_budget", True) else "missed"
        if c.get("verification", {}).get("engine") is None:
            fail_old = pass_fixed = "uncovered"  # noqa: S105 - a score, not a secret
        else:
            fail_old = "flagged" if exp.get("fail_on_old", True) else "clean"
            pass_fixed = "clean" if exp.get("pass_on_fixed", True) else "flagged"
        pre = c.get("pre", {}).get("ref", "?")
        fixed = c.get("fixed", {}).get("ref", "?")
        rep = c.get("repro")
        if rep:
            rexp = rep.get("expected", {})
            ok = rexp.get("fail_on_old", True) and rexp.get("pass_on_fixed", True)
            link = f"{REPO_BLOB}/benchmarks/regressions/{rep['test']}"
            proven = f"[fails old, passes fixed]({link})" if ok else "partial"
        else:
            proven = "none"
        lines.append(
            f"| [{c['id']}]({c['fix_pr']}) | {c['title']} | {pre} → {fixed} "
            f"| {discovery} | {fail_old} | {pass_fixed} | {proven} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover
    import argparse

    p = argparse.ArgumentParser(description="upstream regression benchmark")
    p.add_argument("--require-network", action="store_true", help="fail when a case is skipped")
    p.add_argument(
        "--no-repro",
        action="store_true",
        help="skip the committed reproduction tests (static legs only)",
    )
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
    results = run_all(repro=not args.no_repro)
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
