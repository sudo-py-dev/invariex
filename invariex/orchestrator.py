"""The orchestrator: drives the Invariex loop and owns the job record.

Keeps the LLM agent, the checker and the test runner as separable steps so each
can fail, retry and be swapped. State is persisted after every meaningful step
so a scan can resume. This scaffold runs the loop synchronously; the production
design uses asyncio workers behind the same interface.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .agent import Agent, build_agent
from .config import Settings
from .models import Candidate, Finding, ImpactClass, Job, Phase
from .report import write_reports
from .store import Store


def _git_sha(repo_path: str) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", repo_path, "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def classify_impact(description: str, hint: str) -> ImpactClass:
    """Map free text about a bug to an impact class (used for severity)."""
    text = f"{description} {hint}".lower()
    rules = [
        (("charge", "double", "payment", "billing"), ImpactClass.DOUBLE_CHARGE),
        (("loss", "lost", "drop", "corrupt"), ImpactClass.DATA_LOSS),
        (("deadlock", "livelock", "hang"), ImpactClass.DEADLOCK),
        (("panic", "crash", "unwrap", "abort", "segfault"), ImpactClass.CRASH),
        (("slow", "perf", "latency", "starv"), ImpactClass.PERF),
    ]
    for keywords, impact in rules:
        if any(k in text for k in keywords):
            return impact
    return ImpactClass.OTHER


class Orchestrator:
    def __init__(self, store: Store | None = None, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()
        self.store = store or Store(self.settings.db)

    def create_job(
        self,
        repo_path: str,
        hint: str = "",
        target_modules: list[str] | None = None,
        budget_calls: int = 50,
        model_version: str | None = None,
    ) -> Job:
        job = Job(
            repo_path=str(Path(repo_path).resolve()),
            repo_sha=_git_sha(repo_path),
            hint=hint,
            target_modules=target_modules or [],
            budget_calls=budget_calls,
            model_version=model_version or self.settings.model,
        )
        self.store.save(job)
        return job

    def run(self, job: Job, spec_module: str | None = None) -> Job:
        """Run the loop to completion (or budget exhaustion) over all targets."""
        job.status = "running"
        self.store.save(job)
        agent = build_agent(
            job.repo_path,
            job.model_version,
            spec_module=spec_module,
            api_key=self.settings.anthropic_api_key,
        )
        targets = job.target_modules or [job.hint or "(whole repo)"]
        try:
            for target in targets:
                if job.budget_left() <= 0:
                    break
                self._run_target(job, agent, target)
            job.status = "done"
        except Exception:
            job.status = "failed"
            self.store.save(job)
            raise
        self.store.save(job)
        return job

    def _run_target(self, job: Job, agent: Agent, target: str) -> None:
        job.iteration += 1
        job.calls_used += 1
        result = agent.investigate(target, job.hint)
        ce = result.counterexample

        cand = Candidate(target=target, phase=Phase.CHECK)
        if not ce or ce.get("ok") is not False:
            cand.phase = Phase.DONE
            cand.description = f"No invariant violation found for {target}."
            job.candidates.append(cand)
            self.store.save(job)
            return

        # A counterexample is a lead. Record it, then try to prove it.
        cand.phase = Phase.TRIAGE
        cand.counterexample = ce
        cand.description = ce.get("violated", "model counterexample")
        trace = ce.get("trace", [])
        if trace:
            cand.description += " | trace: " + " -> ".join(
                f"T{s['thread']}:{s['op']}" for s in trace
            )
        job.candidates.append(cand)
        self.store.save(job)

        proven, test_path, patch_path = self._prove(job, cand)
        if not proven:
            cand.phase = Phase.DONE
            self.store.save(job)
            return

        cand.phase = Phase.DONE
        cand.proven = True
        cand.repro_test_path = test_path
        cand.patch_path = patch_path
        cand.impact = classify_impact(cand.description, job.hint)
        cand.reachable_from_public_api = True

        job.findings.append(
            Finding(
                candidate_id=cand.id,
                target=cand.target,
                description=cand.description,
                severity=cand.severity,
                impact=cand.impact,
                repro_test_path=test_path or "(trace replay)",
                patch_path=patch_path,
                bound=ce.get("bound", "unspecified"),
                source_file=target,
            )
        )
        self.store.save(job)

    def _prove(self, job: Job, cand: Candidate) -> tuple[bool, str | None, str | None]:
        """Turn a lead into a proof. Returns (proven, test_path, patch_path).

        The real agent writes and runs a failing test here (write_test/run_test).
        The offline path persists the concrete bounded trace as the proof
        artifact so the pipeline is exercised end to end.
        """
        trace = cand.counterexample.get("trace") if cand.counterexample else None
        if not trace:
            return (False, None, None)
        out = Path(job.repo_path) / ".invariex" / "repro" / f"{cand.id}.trace.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(trace, indent=2), encoding="utf-8")
        return (True, str(out), None)

    def report(self, job: Job, out_dir: str) -> dict[str, str]:
        return write_reports(job, out_dir)
