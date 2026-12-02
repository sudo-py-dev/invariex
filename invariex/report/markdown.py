"""Human-readable Markdown report."""

from __future__ import annotations

from ..models import Job

_PREAMBLE = (
    "> Every finding below has a reproduction test that fails on the current "
    "code. Findings are bounded: the stated bound is the checked size, not an "
    "unbounded proof."
)


def to_markdown(job: Job) -> str:
    lines = [
        "# invariex report",
        "",
        f"- Repo: `{job.repo_path}` @ `{job.repo_sha or 'working tree'}`",
        f"- Hint: {job.hint or '(none)'}",
        f"- Targets: {', '.join(job.target_modules) or '(auto)'}",
        (
            f"- Proven findings: **{len(job.findings)}** "
            f"(from {len(job.candidates)} candidate leads)"
        ),
        "",
        _PREAMBLE,
        "",
    ]
    lines += _warnings_section(job)
    leads = [c for c in job.candidates if not c.proven and c.counterexample]
    if not job.findings:
        lines.append("_No proven bugs. Candidate leads without a failing test are not findings._")
        lines += _leads_section(leads)
        return "\n".join(lines)
    for i, f in enumerate(job.findings, 1):
        lines += [
            f"## {i}. [{f.severity.value.upper()}] {f.target}",
            "",
            f"- **Impact:** {f.impact.value}",
            f"- **Bound:** {f.bound}",
            f"- **Model vs code:** {_validation_line(f.model_validation)}",
            f"- **Model revisions:** {f.model_revisions}",
            f"- **Reproduction:** `{f.repro_test_path}`",
            f"- **Verified by:** `{f.repro_command}` ({f.repro_runs} identical failing runs)"
            if f.repro_command
            else "- **Verified by:** _(not recorded)_",
            f"- **Fix:** {_fix_line(f)}",
            "",
            f.description,
            "",
        ]
    lines += _leads_section(leads)
    return "\n".join(lines)


def _warnings_section(job: Job) -> list[str]:
    if not job.warnings:
        return []
    out = [
        "## Warning: text in the repo tried to address the AI",
        "",
        "The scan treated this as data and did not act on it. Review these lines:",
        "",
    ]
    for w in job.warnings:
        out.append(f"- `{w['source']}:{w['line']}` ({w['kind']}): `{w['excerpt']}`")
    return [*out, ""]


def _leads_section(leads) -> list[str]:
    """Model-only counterexamples. Listed for transparency, never counted as findings."""
    if not leads:
        return []
    out = ["", "## Unproven leads (not findings)", ""]
    for c in leads:
        note = c.proof_note or "no reproduction test"
        out.append(f"- `{c.target}`: {c.description} ({note})")
    out.append("")
    return out


def _validation_line(v: dict) -> str:
    status = (v or {}).get("status", "unvalidated")
    total = (v or {}).get("total", 0)
    if status == "validated":
        return f"validated, 0 mismatches on {total} cases (seed {v.get('seed', 0)})"
    if status == "mismatch":
        return (
            f"**mismatch** on {v.get('mismatch_count', 0)}/{total} cases: the model disagrees "
            "with the code, so the check result may be a modelling artefact"
        )
    return "unvalidated: the model was never compared with the real code"


def _fix_line(f) -> str:
    v = f.fix_verification or {}
    status = v.get("status", "none")
    if status == "verified":
        extra = f"; model check: {v['model_check']}" if v.get("model_check") else ""
        return (
            f"`{f.patch_path}` verified on a clean copy: the reproduction fails before and "
            f"passes after ({v.get('repro_runs_passing', 0)} runs){extra}"
        )
    if status == "failed":
        return f"proposed but NOT verified: {v.get('reason', '')}"
    if status == "unverified":
        return f"proposed, could not be verified: {v.get('reason', '')}"
    return "_not proposed_"
