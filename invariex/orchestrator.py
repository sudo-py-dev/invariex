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

from .agent import Agent, Lead, PatchSpec, ReproSpec, build_agent
from .agent.dryrun import DryRunAgent
from .checker import format_schedule
from .config import Settings
from .gitsafe import git_argv, git_env
from .home import data_home
from .models import Candidate, Finding, ImpactClass, Job, Phase
from .paths import safe_out_dir, safe_state_subdir
from .report import write_reports
from .sandbox import ensure_available
from .store import Store
from .targets import find_targets
from .tools.repro import verify_fix, verify_repro


def _git_sha(repo_path: str) -> str:
    try:
        out = subprocess.run(
            git_argv(repo_path, "rev-parse", "HEAD"),
            env=git_env(),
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

    def run(self, job: Job, spec_module: str | None = None, agent: Agent | None = None) -> Job:
        """Run the loop to completion (or budget exhaustion) over all targets."""
        if agent is None and self.settings.llm_available:
            # The LLM agent writes and runs code. Refuse up front if it cannot be isolated.
            ensure_available(self.settings.sandbox)
        job.status = "running"
        self.store.save(job)
        agent = agent or build_agent(
            job.repo_path,
            job.model_version,
            spec_module=spec_module,
            api_key=self.settings.anthropic_api_key,
            max_revisions=self.settings.max_revisions,
            max_leads=self.settings.max_leads,
            policy=self.settings.sandbox,
        )
        if isinstance(agent, DryRunAgent):
            # Never let the report name a model that did not run.
            job.model_version = "none (offline dry-run agent)"

        targets = job.target_modules or self._auto_targets(job)
        try:
            queue = list(targets)
            i = 0
            while i < len(queue):
                if job.budget_left() <= 0:
                    break
                self._run_target(job, agent, queue[i])
                i += 1
                # Files with another copy of a proven pattern join the queue once each.
                queue.extend(t for t in job.variant_targets if t not in queue)
            job.status = "done"
        except Exception:
            job.status = "failed"
            self.store.save(job)
            raise
        self.store.save(job)
        return job

    def _auto_targets(self, job: Job) -> list[str]:
        """No explicit targets: start from the highest-risk files, not the whole repo."""
        found = [t.path for t in find_targets(job.repo_path, limit=self.settings.max_targets)]
        return found or [job.hint or "(whole repo)"]

    def _run_target(self, job: Job, agent: Agent, target: str) -> None:
        job.iteration += 1
        job.calls_used += 1
        result = agent.investigate(target, job.hint)
        # Revisions spend the same budget as agent calls.
        job.calls_used += len(result.revisions)
        leads = result.all_leads()
        for w in result.warnings:
            if w not in job.warnings and len(job.warnings) < 100:
                job.warnings.append(w)

        if not leads:
            cand = Candidate(target=target, phase=Phase.DONE)
            cand.description = f"No invariant violation found for {target}."
            cand.model_revisions = len(result.revisions)
            cand.revision_log = list(result.revisions)
            job.candidates.append(cand)
            self.store.save(job)
            return

        over = max(0, len(leads) - self.settings.max_leads)
        for lead in leads[: self.settings.max_leads]:
            self._handle_lead(job, target, lead, result.revisions)
        if over:
            job.candidates[-1].proof_note += f" ({over} more counterexamples not examined)"
            self.store.save(job)

    def _handle_lead(self, job: Job, target: str, lead: Lead, revisions: list[dict]) -> None:
        """Triage one counterexample: record the lead, prove it, then try the fix."""
        ce = lead.counterexample
        cand = Candidate(target=target, phase=Phase.TRIAGE)
        cand.counterexample = ce
        cand.model_revisions = len(revisions)
        cand.revision_log = list(revisions)
        cand.model_validation = lead.validation or {"status": "unvalidated", "total": 0}
        cand.description = ce.get("violated", "model counterexample")
        trace = ce.get("trace", [])
        if trace:
            cand.description += " | trace: " + format_schedule(trace)
        job.candidates.append(cand)
        self.store.save(job)

        cand.phase = Phase.PROVE
        self.store.save(job)
        proven, test_path, _ = self._prove(job, cand, lead.repro)
        if not proven:
            # Still a lead: kept on the job for the report, never a finding.
            cand.phase = Phase.TRIAGE
            self.store.save(job)
            return

        cand.phase = Phase.FIX
        cand.proven = True
        cand.repro_test_path = test_path
        cand.fix_verification = self._verify_fix(job, cand, lead.patch, repro_test=test_path or "")
        # A patch is attached to the finding only when it was actually verified.
        verified = cand.fix_verification.get("status") == "verified"
        patch_path = lead.patch.path if lead.patch and verified else None
        cand.patch_path = patch_path
        cand.phase = Phase.DONE
        if any(step.get("kind") in ("deadlock", "livelock") for step in trace):
            cand.impact = ImpactClass.DEADLOCK  # the checker's own verdict, not a text guess
        else:
            cand.impact = classify_impact(cand.description, job.hint)
        # Reachability is not established by the model check; stay conservative.
        cand.reachable_from_public_api = False

        job.findings.append(
            Finding(
                candidate_id=cand.id,
                target=cand.target,
                description=cand.description,
                severity=cand.severity,
                impact=cand.impact,
                repro_test_path=test_path or cand.repro_command,
                patch_path=patch_path,
                bound=ce.get("bound", "unspecified"),
                source_file=target,
                repro_command=cand.repro_command,
                repro_runs=cand.repro_runs,
                model_validation=cand.model_validation,
                fix_verification=cand.fix_verification,
                model_revisions=cand.model_revisions,
                schedule=format_schedule(trace) if trace else "",
                trace=[{k: s.get(k) for k in ("thread", "op", "kind")} for s in trace],
            )
        )
        self.store.save(job)
        if lead.variant:
            self._add_variants(job, cand, lead.variant)

    def _add_variants(self, job: Job, proven: Candidate, variant: dict) -> None:
        """Variant analysis after a proven finding: other copies of the pattern become leads.

        A match is the same shape of code, not a bug: it is recorded as a lead (never a
        finding) and its file is queued as a new target. If the pattern cannot be derived
        or does not match its own origin, that is recorded too; it is not a clean result.
        """
        from .variants import VariantError, scan_regex

        try:
            found, info = scan_regex(
                job.repo_path,
                str(variant.get("snippet", "")),
                str(variant.get("file", "")),
                int(variant.get("line") or 0),
            )
        except VariantError as e:
            note = Candidate(target=str(variant.get("file", "")), phase=Phase.TRIAGE)
            note.description = f"variant analysis of {proven.id} inconclusive"
            note.proof_note = str(e)
            job.candidates.append(note)
            self.store.save(job)
            return
        for v in found:
            lead = Candidate(target=f"{v.file}:{v.line}", phase=Phase.TRIAGE)
            lead.description = f"variant of proven {proven.id}: same code pattern at {v.snippet}"
            lead.proof_note = (
                f"variant lead from a textual {info['engine']} scan of {info['files_scanned']} "
                "files; the pattern matches, the bug is not shown. Needs its own failing test."
            )
            job.candidates.append(lead)
            if v.file not in job.variant_targets and v.file not in job.target_modules:
                job.variant_targets.append(v.file)
        self.store.save(job)

    def _prove(
        self, job: Job, cand: Candidate, repro: ReproSpec | None
    ) -> tuple[bool, str | None, str | None]:
        """The prove-it gate. Returns (proven, test_path, patch_path).

        A model counterexample is only a lead. It becomes a finding when a real
        reproduction command, re-run here, fails identically on the unmodified
        code. The agent's own claim that a test fails is never enough, and a
        trace replay is never a proof. Leads keep their trace for the report.
        """
        trace = cand.counterexample.get("trace") if cand.counterexample else None
        if trace:
            lead = safe_state_subdir(job.repo_path, "leads") / f"{cand.id}.trace.json"
            lead.parent.mkdir(parents=True, exist_ok=True)
            lead.write_text(json.dumps(trace, indent=2), encoding="utf-8")
            cand.lead_trace_path = str(lead)
        replay = cand.counterexample.get("replay") if cand.counterexample else None
        if replay:
            rp = safe_state_subdir(job.repo_path, "leads") / f"{cand.id}.replay.json"
            rp.parent.mkdir(parents=True, exist_ok=True)
            rp.write_text(json.dumps(replay, indent=2, default=repr), encoding="utf-8")
            cand.lead_replay_path = str(rp)
        if repro is None or not repro.command.strip():
            cand.proof_note = "no reproduction test: model counterexample only"
            return (False, None, None)
        verdict = verify_repro(
            job.repo_path,
            repro.command,
            runs=self.settings.repro_runs,
            policy=self.settings.sandbox,
            test_path=repro.test_path,
            strict=True,
        )
        if not verdict.ok:
            cand.proof_note = f"reproduction rejected: {verdict.reason}"
            return (False, None, None)
        cand.repro_command = repro.command
        cand.repro_runs = len(verdict.runs)
        return (True, repro.test_path or None, None)

    def _verify_fix(
        self, job: Job, cand: Candidate, patch: PatchSpec | None, repro_test: str
    ) -> dict:
        """Close the loop: a proposed fix counts only if the repro flips fail -> pass."""
        if patch is None:
            return {"status": "none", "reason": "no fix proposed"}
        verdict = verify_fix(
            job.repo_path,
            patch.path,
            cand.repro_command,
            repro_test,
            fixed_spec_module=patch.fixed_spec_module,
            runs=self.settings.repro_runs,
            policy=self.settings.sandbox,
        )
        return verdict.to_dict()

    def report(self, job: Job, out_dir: str) -> dict[str, str]:
        bases = [job.repo_path, Path(self.settings.db.path).parent, data_home(), Path.cwd()]
        return write_reports(job, safe_out_dir(out_dir, bases))
