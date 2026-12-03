"""Export proven findings in codehawk's ``findings.json`` shape.

codehawk (https://github.com/sudo-py-dev/codehawk) is a Claude Code review plugin: it
reads code and reports security and quality findings, but it does not execute
anything. invariex is the complement for concurrency and distributed-systems bugs: every
finding it exports already has a reproduction that failed on the unmodified code.

The output is a fragment, ``{"findings": [...], "notes": [...]}``, using codehawk's
quality-track shape (category ``concurrency``), so it can be merged into a codehawk
scan's ``.codehawk/findings.json``. Only proven findings are exported; unproven leads
go in ``notes`` so a reviewer can see them without them counting against the score.
"""

from __future__ import annotations

from typing import Any

from ..models import Finding, ImpactClass, Job

# codehawk's maximum score deduction per severity on the code-quality track.
_QUALITY_MAX = {"critical": 25, "high": 12, "medium": 4, "low": 1.5}

_IMPACT_TEXT = {
    ImpactClass.DOUBLE_CHARGE: "A customer can be charged more than once.",
    ImpactClass.DATA_LOSS: "Data can be lost or corrupted.",
    ImpactClass.DEADLOCK: "The system can hang and stop making progress.",
    ImpactClass.CRASH: "The process can crash or abort.",
    ImpactClass.PERF: "Throughput or latency degrades under contention.",
    ImpactClass.OTHER: "An invariant the code relies on can be violated under concurrency.",
}


def _finding(i: int, f: Finding) -> dict[str, Any]:
    desc = f.description
    if f.schedule:
        desc += f"\n\nInterleaving: {f.schedule}"
    if f.repro_command:
        desc += (
            f"\n\nReproduced: `{f.repro_command}` failed identically on {f.repro_runs} runs "
            f"of the unmodified code. Checked bound: {f.bound}."
        )
    fix_status = (f.fix_verification or {}).get("status", "none")
    if fix_status == "verified" and f.patch_path:
        fix = (
            f"Apply `{f.patch_path}` (`git apply`). Verified: the reproduction fails before "
            "the patch and passes after it on a clean copy."
        )
    else:
        fix = (
            "Serialize the conflicting steps (lock, compare-and-set, or fencing token) "
            "and re-run the reproduction."
        )
    sev = f.severity.value
    return {
        "id": f"INV-{i:03d}",
        "title": f"{f.impact.value.replace('_', ' ')}: {f.target}",
        "scoreDeduction": _QUALITY_MAX.get(sev, 0),
        "severity": sev,
        "category": "concurrency",
        "confidence": "high",  # proven by a failing test, not inferred
        "file": f.source_file or f.target,
        "line": max(1, f.source_line),
        "candidates": [],
        "description": desc,
        "impact": _IMPACT_TEXT.get(f.impact, _IMPACT_TEXT[ImpactClass.OTHER]),
        "fix": fix,
    }


def to_codehawk(job: Job) -> dict[str, Any]:
    leads = [c for c in job.candidates if not c.proven and c.counterexample]
    notes = [
        (
            f"invariex ({len(job.findings)} proven, {len(leads)} unproven): every finding has a "
            "reproduction that fails on the unmodified code."
        )
    ]
    if job.status != "done":
        notes.append(f"Scan status: {job.status}. Coverage is incomplete.")
    for candidate in leads:
        note = f"Unproven lead, not scored: {candidate.target}: {candidate.description[:140]}"
        if candidate.proof_note:
            note += f" ({candidate.proof_note})"
        notes.append(note)
    if job.warnings:
        notes.append(
            f"{len(job.warnings)} line(s) in the repo address an AI reader; "
            "see the invariex report."
        )
    return {"findings": [_finding(i, f) for i, f in enumerate(job.findings, 1)], "notes": notes}
