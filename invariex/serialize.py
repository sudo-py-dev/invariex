"""(De)serialization between domain objects and plain JSON-ready dicts.

Kept separate from :mod:`invariex.models` (which defines the dataclasses) and from
:mod:`invariex.store` (which persists them), so the wire format has one home and can
evolve without touching either.
"""

from __future__ import annotations

from typing import Any

from .models import Candidate, Finding, ImpactClass, Job, Phase, Severity


def candidate_to_dict(c: Candidate) -> dict[str, Any]:
    return c.to_dict()


def candidate_from_dict(d: dict[str, Any]) -> Candidate:
    return Candidate(
        id=d["id"],
        target=d["target"],
        phase=Phase(d["phase"]),
        description=d["description"],
        counterexample=d.get("counterexample", {}),
        model_revisions=d.get("model_revisions", 0),
        revision_log=d.get("revision_log", []),
        proven=d.get("proven", False),
        repro_test_path=d.get("repro_test_path"),
        patch_path=d.get("patch_path"),
        impact=ImpactClass(d.get("impact", "other")),
        reachable_from_public_api=d.get("reachable_from_public_api", False),
        repro_command=d.get("repro_command", ""),
        repro_runs=d.get("repro_runs", 0),
        lead_trace_path=d.get("lead_trace_path"),
        lead_replay_path=d.get("lead_replay_path"),
        proof_note=d.get("proof_note", ""),
        model_validation=d.get("model_validation", {}),
        fix_verification=d.get("fix_verification", {}),
    )


def finding_from_dict(d: dict[str, Any]) -> Finding:
    return Finding(
        candidate_id=d["candidate_id"],
        target=d["target"],
        description=d["description"],
        severity=Severity(d["severity"]),
        impact=ImpactClass(d["impact"]),
        repro_test_path=d["repro_test_path"],
        patch_path=d.get("patch_path"),
        bound=d["bound"],
        source_file=d.get("source_file", ""),
        source_line=d.get("source_line", 1),
        repro_command=d.get("repro_command", ""),
        repro_runs=d.get("repro_runs", 0),
        model_validation=d.get("model_validation", {}),
        fix_verification=d.get("fix_verification", {}),
        model_revisions=d.get("model_revisions", 0),
        schedule=d.get("schedule", ""),
        trace=d.get("trace", []),
    )


def job_to_dict(job: Job) -> dict[str, Any]:
    return {
        "id": job.id,
        "repo_path": job.repo_path,
        "repo_sha": job.repo_sha,
        "hint": job.hint,
        "target_modules": job.target_modules,
        "budget_calls": job.budget_calls,
        "calls_used": job.calls_used,
        "iteration": job.iteration,
        "model_version": job.model_version,
        "status": job.status,
        "created_at": job.created_at,
        "candidates": [candidate_to_dict(c) for c in job.candidates],
        "findings": [f.to_dict() for f in job.findings],
        "warnings": job.warnings,
        "variant_targets": job.variant_targets,
    }


def job_from_dict(d: dict[str, Any]) -> Job:
    return Job(
        id=d["id"],
        repo_path=d["repo_path"],
        repo_sha=d["repo_sha"],
        hint=d["hint"],
        target_modules=d["target_modules"],
        budget_calls=d["budget_calls"],
        calls_used=d["calls_used"],
        iteration=d["iteration"],
        model_version=d["model_version"],
        candidates=[candidate_from_dict(c) for c in d.get("candidates", [])],
        findings=[finding_from_dict(f) for f in d.get("findings", [])],
        created_at=d["created_at"],
        status=d["status"],
        warnings=d.get("warnings", []),
        variant_targets=d.get("variant_targets", []),
    )
