"""Recall benchmark: how many known bug patterns do the deterministic engines still find?

Each case in ``benchmarks/recall/`` has a pre-fix file (``pre.py``) and a fixed one
(``fixed.py``). Engines run in-process and need no LLM: static lock discipline, async
check-then-act, the linearizability hunt on a harness, and the bounded checker on a model.

HONEST SCOPE. Every case was written from the description of a bug class in GoBench,
JaConTeBe, DataRaceBench or a published Jepsen analysis. No code or test from those corpora
is included, and Go and Java cases are not covered. The checker cases hand the engine the
model an agent would write, so this measures the engines, not the LLM step. A pass here says
the engines still catch these ten patterns, nothing about real-world recall.
"""

from __future__ import annotations

import importlib.util
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent / "benchmarks" / "recall"


@dataclass
class CaseResult:
    id: str
    engine: str
    found_pre: bool
    flagged_fixed: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "engine": self.engine,
            "found_pre": self.found_pre,
            "flagged_fixed": self.flagged_fixed,
        }


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def detect(engine: str, path: Path, rounds: int = 150, seed: int = 0) -> bool:
    """True when ``engine`` reports a problem in the file."""
    if engine == "lockdiscipline":
        from .lockdiscipline import analyze_source

        return bool(analyze_source(path.read_text()))
    if engine == "asynccheck":
        from .asynccheck import analyze_python

        return bool(analyze_python(path.read_text()))
    if engine == "checker":
        from .checker import check

        res = check(_load(path, f"recall_{path.parent.name}_{path.stem}").MODEL)
        return res.verdict in ("violation", "deadlock")
    if engine == "lin":
        from .linearizability import hunt_module

        mod = _load(path, f"recall_{path.parent.name}_{path.stem}")
        return hunt_module(mod, rounds=rounds, seed=seed, shrink=False).status == "violation"
    raise ValueError(f"unknown engine {engine!r}")


def run_all(root: Path = ROOT, only: set[str] | None = None) -> list[CaseResult]:
    manifest = json.loads((root / "manifest.json").read_text())["cases"]
    out = []
    for c in manifest:
        if only and c["id"] not in only:
            continue
        d = root / "cases" / c["id"]
        out.append(
            CaseResult(
                c["id"],
                c["engine"],
                detect(c["engine"], d / "pre.py"),
                detect(c["engine"], d / "fixed.py"),
            )
        )
    return out


def recall(results: list[CaseResult]) -> float:
    return sum(r.found_pre for r in results) / len(results) if results else 0.0


def format_table(results: list[CaseResult]) -> str:
    rows = [f"{'case':<30} {'engine':<15} {'pre-fix':<8} fixed"]
    for r in results:
        rows.append(
            f"{r.id:<30} {r.engine:<15} {'FOUND' if r.found_pre else 'MISSED':<8} "
            f"{'false positive' if r.flagged_fixed else 'clean'}"
        )
    rows.append(
        f"recall {sum(r.found_pre for r in results)}/{len(results)} = {recall(results):.2f}"
    )
    return "\n".join(rows)


def main() -> int:  # pragma: no cover
    res = run_all()
    print(format_table(res))
    base = json.loads((ROOT / "baseline.json").read_text())
    ok = recall(res) >= base["min_recall"] and not any(r.flagged_fixed for r in res)
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
