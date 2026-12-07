"""Core data structures: jobs, candidates, findings, severity.

These mirror the "job record" described in the design doc: repo SHA, hint,
target modules, budget, loop iteration, model version, open candidates.
"""

from __future__ import annotations

import enum
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any


class Phase(str, enum.Enum):
    """The Invariex loop stages. A candidate moves through these in order."""

    INTENT = "intent"  # agent writes intended behavior as a formal model
    CHECK = "check"  # bounded model checking: code vs model
    TRIAGE = "triage"  # misread (revise model) vs candidate bug
    PROVE = "prove"  # write a real failing test; no test, no report
    FIX = "fix"  # propose a patch and re-check
    DONE = "done"


class ImpactClass(str, enum.Enum):
    DATA_LOSS = "data_loss"
    DOUBLE_CHARGE = "double_charge"
    CRASH = "crash"
    DEADLOCK = "deadlock"
    PERF = "perf"
    OTHER = "other"


# Impact weight used by the severity formula (higher = worse).
_IMPACT_WEIGHT = {
    ImpactClass.DATA_LOSS: 5,
    ImpactClass.DOUBLE_CHARGE: 5,
    ImpactClass.DEADLOCK: 4,
    ImpactClass.CRASH: 3,
    ImpactClass.PERF: 2,
    ImpactClass.OTHER: 1,
}


class Severity(str, enum.Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"

    @classmethod
    def score(cls, impact: ImpactClass, reachable_from_public_api: bool) -> Severity:
        """Severity = impact class x reachability from public API (per the plan)."""
        weight = _IMPACT_WEIGHT[impact] * (2 if reachable_from_public_api else 1)
        if weight >= 8:
            return cls.CRITICAL
        if weight >= 5:
            return cls.HIGH
        if weight >= 3:
            return cls.MEDIUM
        return cls.LOW


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


@dataclass
class Candidate:
    """A suspected divergence between code and model, awaiting proof."""

    id: str = field(default_factory=lambda: _new_id("cand"))
    target: str = ""  # source module/function under scrutiny
    phase: Phase = Phase.INTENT
    description: str = ""
    counterexample: dict[str, Any] = field(default_factory=dict)  # trace from checker
    model_revisions: int = 0
    revision_log: list[dict[str, Any]] = field(default_factory=list)  # why the model changed
    proven: bool = False  # a failing test reproduces it
    repro_test_path: str | None = None
    patch_path: str | None = None
    impact: ImpactClass = ImpactClass.OTHER
    reachable_from_public_api: bool = False
    repro_command: str = ""  # command that was verified to fail on the unmodified code
    repro_runs: int = 0  # how many consecutive runs failed identically
    lead_trace_path: str | None = None  # model-only counterexample (a lead, not a finding)
    lead_replay_path: str | None = None  # seed, plan and schedule to rerun the lead
    proof_note: str = ""  # why the lead was not promoted to a finding
    model_validation: dict[str, Any] = field(default_factory=dict)  # differential-test result
    fix_verification: dict[str, Any] = field(default_factory=dict)  # verify_fix result

    @property
    def severity(self) -> Severity:
        return Severity.score(self.impact, self.reachable_from_public_api)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["phase"] = self.phase.value
        d["impact"] = self.impact.value
        d["severity"] = self.severity.value
        return d


@dataclass
class Finding:
    """A proven bug: a candidate that reproduces on a real failing test.

    The report only ever contains findings, never raw candidates. That is the
    core trust mechanism and the one thing the plan says not to cut.
    """

    candidate_id: str
    target: str
    description: str
    severity: Severity
    impact: ImpactClass
    repro_test_path: str
    patch_path: str | None
    bound: str  # e.g. "N<=3 threads, K<=5 ops"
    source_file: str = ""
    source_line: int = 1
    repro_command: str = ""
    repro_runs: int = 0
    model_validation: dict[str, Any] = field(default_factory=dict)
    fix_verification: dict[str, Any] = field(default_factory=dict)
    model_revisions: int = 0
    schedule: str = ""  # the interleaving that violates the invariant, human-readable
    trace: list[dict[str, Any]] = field(default_factory=list)  # [{thread, op, kind}] (no states)

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "target": self.target,
            "description": self.description,
            "severity": self.severity.value,
            "impact": self.impact.value,
            "repro_test_path": self.repro_test_path,
            "patch_path": self.patch_path,
            "bound": self.bound,
            "source_file": self.source_file,
            "source_line": self.source_line,
            "repro_command": self.repro_command,
            "repro_runs": self.repro_runs,
            "model_validation": self.model_validation,
            "fix_verification": self.fix_verification,
            "model_revisions": self.model_revisions,
            "schedule": self.schedule,
            "trace": self.trace,
        }


@dataclass
class Job:
    """Everything needed to resume a scan: the design doc's 'job record'."""

    id: str = field(default_factory=lambda: _new_id("job"))
    repo_path: str = ""
    repo_sha: str = ""
    hint: str = ""
    target_modules: list[str] = field(default_factory=list)
    budget_calls: int = 50  # max model revisions per target (plan: 50)
    calls_used: int = 0
    iteration: int = 0
    model_version: str = "claude-opus-5-5"
    candidates: list[Candidate] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    status: str = "created"  # created | running | done | failed
    # Instruction-like or hidden text found in the repo, for the report (see untrusted.py).
    warnings: list[dict] = field(default_factory=list)
    # Files holding another copy of a proven pattern; investigated after the planned targets.
    variant_targets: list[str] = field(default_factory=list)

    def budget_left(self) -> int:
        return max(0, self.budget_calls - self.calls_used)
