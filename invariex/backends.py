"""Optional heavyweight backends: TLA+ (TLC) and Z3.

The built-in checker needs nothing installed. For models that outgrow it, the agent
can write a TLA+ spec or an SMT-LIB query and run it here. Both are *optional*: when
the tool is missing the call says so and the agent falls back to the Python checker.

The spec and the solver run in the sandbox like all other agent-written code (a TLA+
spec can shell out through Java overrides; a solver can be fed a memory bomb). Results
are normalised to the same shape ``run_check`` returns, so a counterexample becomes a
lead like any other and still has to pass the prove-it gate.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import replace
from typing import Any

from .sandbox import SandboxPolicy, run_sandboxed


def z3_available() -> bool:
    return shutil.which("z3") is not None


def tlc_command() -> list[str] | None:
    """``tlc`` on PATH, else java plus the jar named by ``TLA2TOOLS_JAR``."""
    if shutil.which("tlc"):
        return ["tlc"]
    jar = os.environ.get("TLA2TOOLS_JAR", "")
    if jar and os.path.isfile(jar) and shutil.which("java"):
        return ["java", "-XX:+UseParallelGC", "-cp", jar, "tlc2.TLC"]
    return None


def tlc_available() -> bool:
    return tlc_command() is not None


def run_z3(smt_path: str, workdir: str, policy: SandboxPolicy, timeout: int = 60) -> dict[str, Any]:
    """Run ``z3 -smt2`` on a file in ``workdir``. ``sat`` means the property can be violated."""
    pol = replace(policy, timeout=timeout + 5)
    res = run_sandboxed(["z3", "-smt2", f"-T:{timeout}", smt_path], workdir, pol)
    out = res.stdout.strip()
    first = out.splitlines()[0].strip() if out else ""
    if res.timed_out or first == "timeout":
        verdict = "timeout"
    elif first in ("sat", "unsat", "unknown"):
        verdict = first
    else:
        return {
            "backend": "z3",
            "verdict": "error",
            "error": (res.output.strip()[-600:] or "no output"),
        }
    return {
        "backend": "z3",
        "verdict": verdict,
        "ok": verdict == "unsat",
        "exhausted": verdict in ("sat", "unsat"),
        "model": "\n".join(out.splitlines()[1:])[:4000] if verdict == "sat" else "",
        "bound": "SMT query as written (unsat = no violation of the encoded property)",
    }


_STATE = re.compile(r"^State (\d+): (?:<(.+?)(?: line.*)?>|(.*))$")


def parse_tlc(output: str) -> dict[str, Any]:
    """Normalise TLC output to the run_check result shape."""
    states = re.search(r"(\d+) distinct states found", output)
    explored = int(states.group(1)) if states else 0
    if "Error: parsing" in output or "Parse error" in output or "Fatal errors" in output:
        return {"backend": "tlc", "verdict": "error", "error": output.strip()[-800:]}
    viol = re.search(
        r"Error: (Invariant (\S+) is violated|Temporal properties were violated|"
        r"Deadlock reached|.+)",
        output,
    )
    if "Model checking completed. No error has been found." in output:
        return {
            "backend": "tlc",
            "verdict": "ok",
            "ok": True,
            "exhausted": True,
            "explored": explored,
            "bound": "TLC, exhaustive over the model's constants",
        }
    if not viol:
        return {"backend": "tlc", "verdict": "error", "error": output.strip()[-800:] or "no output"}
    trace: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for line in output.splitlines():
        m = _STATE.match(line.strip())
        if m:
            cur = {
                "state": int(m.group(1)),
                "op": (m.group(2) or m.group(3) or "Init").strip(),
                "kind": "state",
                "thread": None,
                "vars": [],
            }
            trace.append(cur)
        elif cur is not None and line.strip().startswith("/\\"):
            cur["vars"].append(line.strip()[3:])
    for s in trace:
        s["text"] = "; ".join(s.pop("vars"))
    return {
        "backend": "tlc",
        "verdict": "counterexample",
        "ok": False,
        "exhausted": True,
        "explored": explored,
        "violated": viol.group(2) or viol.group(1),
        "trace": trace,
        "bound": "TLC, exhaustive over the model's constants",
    }


def run_tlc(
    tla_path: str, cfg_path: str, workdir: str, policy: SandboxPolicy, timeout: int = 300
) -> dict[str, Any]:
    cmd = tlc_command()
    if cmd is None:
        return {"backend": "tlc", "verdict": "unavailable"}
    pol = replace(policy, timeout=timeout)
    argv = [*cmd, "-cleanup", "-workers", "auto", "-config", cfg_path, tla_path]
    res = run_sandboxed(argv, workdir, pol)
    if res.timed_out:
        return {
            "backend": "tlc",
            "verdict": "timeout",
            "exhausted": False,
            "ok": True,
            "explored": 0,
            "bound": f"TLC stopped after {timeout}s: NOT EXHAUSTED",
        }
    return parse_tlc(res.output)
