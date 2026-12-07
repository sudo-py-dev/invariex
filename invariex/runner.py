"""Execute agent-written Python (models, harnesses) inside the sandbox.

The built-in specs under ``invariex.specs`` ship with invariex and are imported
in-process. Anything else, such as a model the LLM wrote into the target repo or a
differential harness, is untrusted code: importing it would run it with the
scanner's own permissions. These helpers run it in :func:`run_sandboxed` instead
and exchange only JSON with the child.
"""

from __future__ import annotations

import json
from typing import Any

from .sandbox import SandboxPolicy, SandboxUnavailable, run_sandboxed

BUILTIN_PREFIX = "invariex.specs."

_CHILD = r"""
import os, sys
# The scanned repo is untrusted. `python3 -c` puts the working directory first on
# sys.path, so a repo with an `invariex/` folder or a `json.py` would replace the real
# module. Take the repo off the path and load invariex first; the repo is added last
# (in _load), after the standard library and invariex, so it cannot shadow either.
_REPO = os.getcwd()
sys.path[:] = [p for p in sys.path if p not in ("", ".", "/work", _REPO)]
import importlib, json, random
import invariex

def _load(name):
    for root in ("/work", _REPO):
        if os.path.isdir(root) and root not in sys.path:
            sys.path.append(root)
    return importlib.import_module(name)

req = json.load(sys.stdin)
mode = req["mode"]
if mode == "check":
    from invariex.checker import ConcurrencyModel, check, format_schedule
    mod = _load(req["module"])
    model = getattr(mod, "MODEL", None)
    if not isinstance(model, ConcurrencyModel):
        print(json.dumps({"error": "module does not define a ConcurrencyModel MODEL"}))
        raise SystemExit(0)
    r = check(model, max_threads=req.get("max_threads"))
    print(json.dumps({
        "ok": r.ok, "exhausted": r.exhausted, "bound": r.bound, "explored": r.explored,
        "violated": getattr(r, "violated", None), "verdict": r.verdict, "trace": r.trace,
        "schedule": "" if r.ok else format_schedule(r.trace),
        "preemptions": r.preemptions, "minimized": r.minimized,
        "preemption_bound": r.preemption_bound, "unreached": r.unreached,
        "liveness": r.liveness,
    }, default=list))
elif mode == "sanity":
    from invariex.checker import ConcurrencyModel
    from invariex.sanity import sanity_check
    mod = _load(req["module"])
    model = getattr(mod, "MODEL", None)
    if not isinstance(model, ConcurrencyModel):
        print(json.dumps({"error": "module does not define a ConcurrencyModel MODEL"}))
        raise SystemExit(0)
    print(json.dumps(sanity_check(model).to_dict()))
elif mode in ("cases", "diff"):
    from invariex.differential import run_differential
    mod = _load(req["module"])
    model, generate = mod.model, mod.generate
    boundary = list(getattr(mod, "BOUNDARY", ()))
    if mode == "cases":
        rng = random.Random(req["seed"])
        cases = [*boundary, *(generate(rng) for _ in range(req["n"]))]
        print(json.dumps({"cases": cases}, default=list))
    else:
        if req.get("real_outputs") is not None:
            outs = iter(req["real_outputs"])
            real = lambda case: next(outs)
        else:
            real = mod.real
        rep = run_differential(model, real, generate, n=req["n"], seed=req["seed"],
                               boundary=boundary, compare=getattr(mod, "compare", None))
        print(json.dumps(rep.to_dict(), default=repr))
elif mode == "http_race":
    from invariex.httprace import serve_and_run
    try:
        print(json.dumps(serve_and_run(req["cfg"]), default=repr))
    except ValueError as e:
        print(json.dumps({"error": str(e)}))
elif mode == "mine":
    import os
    from invariex.invmine import mine_run
    print(json.dumps(mine_run({**req["cfg"], "root": os.getcwd()}), default=repr))
elif mode == "faults":
    import os
    from invariex.faults import check_faults
    try:
        print(json.dumps(check_faults(req["cfg"], os.getcwd()), default=repr))
    except ValueError as e:
        print(json.dumps({"error": str(e)}))
elif mode == "sim":
    from invariex.simulation import explore
    cfg = req["cfg"]
    mod = _load(cfg["module"])
    main = getattr(mod, cfg.get("entry") or "main", None)
    if not callable(main):
        print(json.dumps({"error": "module has no callable entry (default `main(net)`)"}))
        raise SystemExit(0)
    net = {k: cfg[k] for k in ("drop", "duplicate", "min_delay", "max_delay") if k in cfg}
    print(json.dumps(explore(main, cfg["seeds"], cfg["start_seed"],
                             getattr(mod, "CHECK", None), **net), default=repr))
elif mode == "crash":
    import os
    from invariex.crashpoints import check_crashes
    try:
        print(json.dumps(check_crashes(req["cfg"], os.getcwd()), default=repr))
    except ValueError as e:
        print(json.dumps({"error": str(e)}))
elif mode == "lin_plans":
    from invariex.linearizability import plans_from_module
    mod = _load(req["module"])
    print(json.dumps({"plans": plans_from_module(mod, req["rounds"], req["seed"])}, default=list))
elif mode == "lin":
    from invariex.linearizability import hunt_module
    mod = _load(req["module"])
    try:
        rep = hunt_module(mod, rounds=req["rounds"], seed=req["seed"],
                          recorded=req.get("histories"))
    except ValueError as e:
        print(json.dumps({"error": str(e)}))
        raise SystemExit(0)
    print(json.dumps(rep.to_dict(), default=repr))
elif mode == "isolation":
    from invariex.isolation import find_anomalies, sqlite_rmw_history
    cfg = req["cfg"]
    try:
        hist = sqlite_rmw_history(cfg["immediate"], cfg["workers"], cfg["rounds"])
        out = find_anomalies(hist)
        out["history"] = hist
        print(json.dumps(out, default=repr))
    except ValueError as e:
        print(json.dumps({"error": str(e)}))
"""


class RunnerError(RuntimeError):
    """The sandboxed child failed, timed out or printed something unusable."""


def is_builtin(module: str) -> bool:
    return module.startswith(BUILTIN_PREFIX)


def _call(
    request: dict[str, Any], workdir: str, policy: SandboxPolicy | None, copy: bool = True
) -> dict[str, Any]:
    res = run_sandboxed(
        ["python3", "-c", _CHILD],
        workdir,
        policy,
        stdin=json.dumps(request),
        copy=copy,
        env={"PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": _package_root()},
    )
    if res.timed_out:
        raise RunnerError("timed out")
    if res.returncode != 0:
        raise RunnerError(f"child exited {res.returncode}: {res.stderr.strip()[-400:]}")
    try:
        return json.loads(res.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as e:
        raise RunnerError(f"child printed no JSON: {res.stdout[-200:]!r}") from e


def _package_root() -> str:
    from pathlib import Path

    return str(Path(__file__).resolve().parent.parent)


def check_module(
    module: str,
    workdir: str,
    max_threads: int | None = None,
    policy: SandboxPolicy | None = None,
    *,
    copy: bool = True,
) -> dict[str, Any]:
    """Model-check ``module`` (a spec the agent wrote) in a sandbox; returns a dict."""
    out = _call(
        {"mode": "check", "module": module, "max_threads": max_threads}, workdir, policy, copy
    )
    if "error" in out:
        raise RunnerError(out["error"])
    return out


def sanity_module(module: str, workdir: str, policy: SandboxPolicy | None = None) -> dict[str, Any]:
    out = _call({"mode": "sanity", "module": module}, workdir, policy)
    if "error" in out:
        raise RunnerError(out["error"])
    return out


def sandbox_cases(
    module: str, workdir: str, n: int, seed: int, policy: SandboxPolicy | None
) -> list[Any]:
    return _call({"mode": "cases", "module": module, "n": n, "seed": seed}, workdir, policy)[
        "cases"
    ]


def sandbox_diff(
    module: str,
    workdir: str,
    n: int,
    seed: int,
    policy: SandboxPolicy | None,
    real_outputs: list[Any] | None = None,
) -> dict[str, Any]:
    return _call(
        {"mode": "diff", "module": module, "n": n, "seed": seed, "real_outputs": real_outputs},
        workdir,
        policy,
    )


def sandbox_lin_plans(
    module: str, workdir: str, rounds: int, seed: int, policy: SandboxPolicy | None
) -> list[Any]:
    """Operation plans from a linearizability harness, for an external command to run."""
    out = _call(
        {"mode": "lin_plans", "module": module, "rounds": rounds, "seed": seed}, workdir, policy
    )
    return out["plans"]


def sandbox_lin(
    module: str,
    workdir: str,
    rounds: int,
    seed: int,
    policy: SandboxPolicy | None,
    histories: list[Any] | None = None,
) -> dict[str, Any]:
    """Record (or take) histories and check them for linearizability, in the sandbox."""
    out = _call(
        {"mode": "lin", "module": module, "rounds": rounds, "seed": seed, "histories": histories},
        workdir,
        policy,
    )
    if "error" in out and "status" not in out:
        raise RunnerError(out["error"])
    return out


def sandbox_isolation(
    cfg: dict[str, Any], workdir: str, policy: SandboxPolicy | None
) -> dict[str, Any]:
    """Record real SQLite transactions and check them, both inside the sandbox."""
    out = _call({"mode": "isolation", "cfg": cfg}, workdir, policy)
    if "error" in out and "ok" not in out:
        raise RunnerError(out["error"])
    return out


def sandbox_http_race(
    cfg: dict[str, Any], workdir: str, policy: SandboxPolicy | None
) -> dict[str, Any]:
    """Start the target server and race it, both inside the sandbox (loopback only)."""
    out = _call({"mode": "http_race", "cfg": cfg}, workdir, policy)
    if "error" in out and "status" not in out:
        raise RunnerError(out["error"])
    return out


def sandbox_sim(cfg: dict[str, Any], workdir: str, policy: SandboxPolicy | None) -> dict[str, Any]:
    """Explore seeds of a simulated asyncio program, entirely inside the sandbox."""
    out = _call({"mode": "sim", "cfg": cfg}, workdir, policy)
    if "error" in out and "verdict" not in out:
        raise RunnerError(out["error"])
    return out


def sandbox_crash(
    cfg: dict[str, Any], workdir: str, policy: SandboxPolicy | None
) -> dict[str, Any]:
    """Record a workload and replay its crash states, workload and recovery both sandboxed."""
    out = _call({"mode": "crash", "cfg": cfg}, workdir, policy)
    if "error" in out and "verdict" not in out:
        raise RunnerError(out["error"])
    return out


def sandbox_faults(
    cfg: dict[str, Any], workdir: str, policy: SandboxPolicy | None
) -> dict[str, Any]:
    """Run a command with injected syscall faults, supervisor and command both sandboxed."""
    out = _call({"mode": "faults", "cfg": cfg}, workdir, policy)
    if "error" in out and "verdict" not in out:
        raise RunnerError(out["error"])
    return out


def sandbox_mine(cfg: dict[str, Any], workdir: str, policy: SandboxPolicy | None) -> dict[str, Any]:
    """Run a command's tests with the invariant tracer attached, inside the sandbox."""
    out = _call({"mode": "mine", "cfg": cfg}, workdir, policy)
    if "error" in out and "candidates" not in out:
        raise RunnerError(out["error"])
    return out


__all__ = [
    "RunnerError",
    "SandboxUnavailable",
    "check_module",
    "is_builtin",
    "sandbox_cases",
    "sandbox_crash",
    "sandbox_diff",
    "sandbox_faults",
    "sandbox_http_race",
    "sandbox_isolation",
    "sandbox_lin",
    "sandbox_lin_plans",
    "sandbox_mine",
    "sandbox_sim",
    "sanity_module",
]
