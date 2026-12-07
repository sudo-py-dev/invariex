"""Human-readable Markdown report."""

from __future__ import annotations

from ..agent.base import REPRO_ONLY_BOUND
from ..models import Job
from . import safe

_PREAMBLE = (
    "> Every finding below has a reproduction test that fails on the current "
    "code. Findings are bounded: the stated bound is the checked size, not an "
    "unbounded proof."
)


def to_markdown(job: Job) -> str:
    leads = [c for c in job.candidates if not c.proven and c.counterexample]
    lines = [
        "# invariex report",
        "",
        f"- **Status:** {job.status}",
        f"- **Repository:** `{job.repo_path}` @ `{job.repo_sha or 'working tree'}`",
        f"- **Targets:** {', '.join(job.target_modules) or 'Automatic selection'}",
        f"- **Hint:** {job.hint or 'None'}",
        "",
    ]
    lines += _summary_section(job, len(leads))
    lines += _warnings_section(job)
    if not job.findings:
        lines.append("**No proven bugs recorded.**")
        lines += _leads_section(leads)
        return "\n".join(lines)
    lines += ["## Findings", "", _PREAMBLE, ""]
    for i, f in enumerate(job.findings, 1):
        lines += [
            f"### {i}. [{f.severity.value.upper()}] {safe.text(f.target, one_line=True)}",
            "",
            safe.text(f.description),
            "",
            f"- **Impact:** {f.impact.value}",
            f"- **Bound:** {f.bound}",
            *(
                ["- **Model:** none; the reproduction test is the whole evidence"]
                if f.bound == REPRO_ONLY_BOUND
                else [
                    f"- **Model vs code:** {_validation_line(f.model_validation)}",
                    f"- **Model revisions:** {f.model_revisions}",
                ]
            ),
            f"- **Reproduction:** {safe.code(f.repro_test_path)}",
            f"- **Verified by:** {safe.code(f.repro_command)} "
            f"({f.repro_runs} identical failing runs)"
            if f.repro_command
            else "- **Verified by:** _(not recorded)_",
            f"- **Fix:** {_fix_line(f)}",
            "",
            *_schedule_block(f),
            *_reproduce_block(f),
        ]
    lines += _leads_section(leads)
    return "\n".join(lines)


def _summary_section(job: Job, lead_count: int) -> list[str]:
    sev: dict[str, int] = {}
    for f in job.findings:
        sev[f.severity.value] = sev.get(f.severity.value, 0) + 1
    verified = sum(
        1 for f in job.findings if (f.fix_verification or {}).get("status") == "verified"
    )
    validated = sum(
        1 for f in job.findings if (f.model_validation or {}).get("status") == "validated"
    )
    by_sev = ", ".join(f"{n} {s}" for s, n in sorted(sev.items())) or "none"
    return [
        "## Summary",
        "",
        "| Metric | Result |",
        "|---|---|",
        f"| Proven findings | {len(job.findings)} ({by_sev}) |",
        f"| Candidate leads | {len(job.candidates)} |",
        f"| Unproven leads | {lead_count} |",
        f"| Models validated against the code | {validated}/{len(job.findings)} |",
        f"| Fixes verified (fail -> pass) | {verified}/{len(job.findings)} |",
        f"| Model checks / revisions used | {job.calls_used}/{job.budget_calls} |",
        f"| Model | `{job.model_version}` |",
        "",
    ]


def _schedule_block(f) -> list[str]:
    if not f.trace:
        return []
    out = ["**Interleaving that triggers it**", ""]
    for n, s in enumerate(f.trace, 1):
        kind = s.get("kind", "op")
        if kind == "deadlock":
            out.append(f"{n}. **deadlock**: every unfinished thread is waiting and none can move")
            continue
        if kind == "cycle":
            out.append(f"{n}. *the steps below repeat forever:*")
            continue
        if kind == "livelock":
            out.append(f"{n}. **livelock**: back to the start of the cycle, no thread finishes")
            continue
        who = f"thread {s['thread']}" if kind != "fault" else "environment"
        out.append(f"{n}. {who}: `{s['op']}`" + (" (crash)" if kind == "crash" else ""))
    return [*out, ""]


def _reproduce_block(f) -> list[str]:
    if not f.repro_command:
        return []
    out = [
        "**Reproduce** (fails every run on the unmodified code)",
        "",
        *safe.block(f.repro_command),
        "",
    ]
    if f.patch_path and (f.fix_verification or {}).get("status") == "verified":
        out += [
            (
                "Apply the verified fix with "
                f"{safe.code(f'git apply {f.patch_path}')}, then re-run the command."
            ),
            "",
        ]
    return out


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
        out.append(
            f"- {safe.code(c.target)}: {safe.text(c.description, one_line=True)} "
            f"({safe.text(note, one_line=True)})"
        )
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
            f"{safe.code(f.patch_path)} verified on a clean copy: the reproduction fails "
            f"before and passes after ({v.get('repro_runs_passing', 0)} runs){extra}"
        )
    if status == "failed":
        return f"proposed but NOT verified: {safe.text(v.get('reason', ''), one_line=True)}"
    if status == "unverified":
        return f"proposed, could not be verified: {safe.text(v.get('reason', ''), one_line=True)}"
    return "_not proposed_"
