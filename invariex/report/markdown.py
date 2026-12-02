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
            f"- **Reproduction:** `{f.repro_test_path}`",
            f"- **Verified by:** `{f.repro_command}` ({f.repro_runs} identical failing runs)"
            if f.repro_command
            else "- **Verified by:** _(not recorded)_",
            f"- **Fix:** {'`' + f.patch_path + '`' if f.patch_path else '_not proposed_'}",
            "",
            f.description,
            "",
        ]
    lines += _leads_section(leads)
    return "\n".join(lines)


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
