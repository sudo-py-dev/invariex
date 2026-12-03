"""Is an "OK" from the checker worth anything? Vacuity and mutation checks.

A model that passes proves little if it cannot fail. Common ways an agent-written
model is hollow, all cheap to detect:

* the invariant is already false at the start, or can never be false;
* an op never changes any state, so it does not model the code it stands for;
* a fault or crash is declared but never fires;
* a ``reachable`` ("sometimes") property never holds, so the model never gets to the
  situation it was written to explore;
* **mutation**: remove one op from the program and re-check. If *no* removal ever
  changes the verdict, the invariant is not constrained by the ops at all. Mutants that
  survive are listed so the agent can see which steps the property does not depend on.

Findings are warnings about the model, not about the code. Mutation is skipped for
models whose ops jump (retry loops), since dropping an op would shift the targets.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field, replace
from typing import Any

from .checker import ConcurrencyModel, _entry, check

MAX_MUTANTS = 40
_MUTANT_STATES = 200_000


@dataclass
class SanityReport:
    issues: list[dict[str, str]] = field(default_factory=list)  # vacuity problems
    mutants_total: int = 0
    mutants_killed: int = 0
    survivors: list[str] = field(default_factory=list)
    mutation_skipped: str = ""
    baseline: str = ""  # ok | counterexample | inconclusive

    @property
    def status(self) -> str:
        return "suspect" if self.issues else "sane"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "baseline": self.baseline,
            "issues": self.issues,
            "mutants_total": self.mutants_total,
            "mutants_killed": self.mutants_killed,
            "survivors": self.survivors,
            "mutation_skipped": self.mutation_skipped,
        }


def _run(model: ConcurrencyModel):
    # Only the verdict matters here, so skip turning a trace into a minimal one.
    return check(model, max_states=_MUTANT_STATES, minimize=False)


def _verdict(model: ConcurrencyModel, res=None) -> str:
    res = res if res is not None else _run(model)
    if not res.ok:
        return "counterexample"  # an invariant violation, a deadlock or a livelock
    return "ok" if res.exhausted else "inconclusive"


def _observed(model: ConcurrencyModel):
    """Re-run the check with probes on every op/fault to see what actually happens."""
    changed: dict[str, bool] = {}
    ran: set[str] = set()
    jumped = [False]
    fired: set[str] = set()
    seen_true = [0]

    def probe(name, op, guard=None):
        def wrapped(state, tid):
            before = copy.deepcopy(state)
            out = op(state, tid)
            new = (
                out[0]
                if isinstance(out, tuple) and len(out) == 2 and isinstance(out[1], int)
                else out
            )
            if isinstance(out, tuple) and len(out) == 2 and isinstance(out[1], int):
                jumped[0] = True
            ran.add(name)
            changed[name] = changed.get(name, False) or new != before
            return out

        return (name, wrapped) if guard is None else (name, wrapped, guard)

    def wrap_prog(prog):
        return [probe(*_entry(e)) for e in prog]

    def fault_probe(f):
        def apply(state):
            fired.add(f.name)
            return f.apply(state)

        return replace(f, apply=apply)

    def inv(state):
        ok = model.invariant(state)
        if ok:
            seen_true[0] += 1
        return ok

    probed = replace(
        model,
        ops=wrap_prog(model.ops),
        programs=[wrap_prog(p) for p in model.programs] if model.programs is not None else None,
        faults=[fault_probe(f) for f in model.faults],
        invariant=inv,
    )
    check(probed, max_states=_MUTANT_STATES, minimize=False, liveness=False)
    return changed, ran, fired, jumped[0]


def sanity_check(model: ConcurrencyModel) -> SanityReport:
    rep = SanityReport()
    if not model.invariant(copy.deepcopy(model.initial)):
        rep.issues.append(
            {"kind": "initial-violation", "detail": "invariant is false before any step"}
        )
    base = _run(model)
    rep.baseline = _verdict(model, base)
    if rep.baseline == "ok":
        for name in base.unreached:
            rep.issues.append(
                {
                    "kind": "unreached-property",
                    "detail": f"reachable property '{name}' never held in any schedule",
                }
            )
    changed, ran, fired, jumped = _observed(model)
    names = {e[0] for e in model.ops} | {e[0] for p in (model.programs or []) for e in p}
    for n in sorted(names):
        if rep.baseline == "counterexample":
            break  # the search stops at the first violation, so unseen ops prove nothing
        if n not in ran:
            rep.issues.append(
                {"kind": "unreachable-op", "detail": f"op '{n}' never ran in any schedule"}
            )
        elif not changed.get(n):
            rep.issues.append({"kind": "no-op", "detail": f"op '{n}' never changed state"})
    if rep.baseline != "counterexample":
        for f in model.faults:
            if f.name not in fired:
                rep.issues.append(
                    {"kind": "fault-never-fires", "detail": f"fault '{f.name}' never fired"}
                )
    _mutate(model, rep, jumped)
    return rep


def _mutate(model: ConcurrencyModel, rep: SanityReport, jumped: bool) -> None:
    if rep.baseline != "ok":
        rep.mutation_skipped = f"baseline is {rep.baseline}; mutation compares against a clean run"
        return
    if jumped:
        rep.mutation_skipped = "ops jump (retry loops); dropping an op would shift targets"
        return
    progs = list(model.programs) if model.programs is not None else None
    mutants: list[tuple[str, ConcurrencyModel]] = []
    if progs is None:
        for i, entry in enumerate(model.ops):
            name = entry[0]
            ops = [o for j, o in enumerate(model.ops) if j != i]
            mutants.append((f"drop {name}", replace(model, ops=ops)))
    else:
        for t, prog in enumerate(progs):
            for i, entry in enumerate(prog):
                name = entry[0]
                new = [o for j, o in enumerate(prog) if j != i]
                mutants.append(
                    (
                        f"drop {name} (thread {t})",
                        replace(model, programs=[*progs[:t], new, *progs[t + 1 :]]),
                    )
                )
    rep.mutants_total = min(len(mutants), MAX_MUTANTS)
    for label, m in mutants[:MAX_MUTANTS]:
        if _verdict(m) == "counterexample":
            rep.mutants_killed += 1
        else:
            rep.survivors.append(label)
    if rep.mutants_total and rep.mutants_killed == 0:
        rep.issues.append(
            {
                "kind": "invariant-insensitive",
                "detail": "removing any single op never changes the result: the invariant may not "
                "depend on the modelled steps",
            }
        )


def format_report(rep: SanityReport) -> str:
    lines = [f"{rep.status.upper()} (baseline: {rep.baseline})"]
    lines += [f"  - {i['kind']}: {i['detail']}" for i in rep.issues]
    if rep.mutation_skipped:
        lines.append(f"  mutation skipped: {rep.mutation_skipped}")
    else:
        lines.append(
            f"  mutation: {rep.mutants_killed}/{rep.mutants_total} single-op removals detected"
        )
        if rep.survivors:
            lines.append("  not detected: " + ", ".join(rep.survivors))
    return "\n".join(lines)
