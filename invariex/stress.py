"""Build and judge stress runs: race detectors and schedule perturbation per language.

Pure helpers (no process spawning) so they test without a sandbox. The tool in
``invariex.tools.stress`` runs the commands built here.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field

LANGUAGES = ("go", "c", "cpp", "rust", "python")
MAX_RUNS = 50

# Reports a race detector prints. A hit is a real detector finding, not a flake.
RACE_PATTERNS = (
    re.compile(r"WARNING: DATA RACE"),  # Go -race
    re.compile(r"WARNING: ThreadSanitizer: .*"),  # TSan (C, C++, Rust)
    re.compile(r"SUMMARY: ThreadSanitizer: .*"),
)

# Python: shrink the GIL switch interval and yield at random between lines of project code, so
# threads interleave in places the default 5 ms interval almost never reaches. It does not
# prove the absence of a race; it makes one more likely to show.
PY_BOOT = r"""
import os, random, runpy, sys, threading, time
seed = int(os.environ.get("INVARIEX_STRESS_SEED", "0"))
rng = random.Random(seed)
sys.setswitchinterval(1e-6)
_skip = tuple(os.path.dirname(os.__file__) + os.sep for _ in (0,)) + (
    os.path.join(sys.prefix, "lib"),
)
def _line(frame, event, arg):
    if event == "line" and rng.random() < 0.3:
        time.sleep(0)
    return _line
def _call(frame, event, arg):
    fn = frame.f_code.co_filename
    if fn.startswith(_skip) or "site-packages" in fn or fn.startswith("<"):
        return None
    return _line
sys.settrace(_call)
threading.settrace(_call)
args = sys.argv[1:]
if args and args[0] == "-m":
    sys.argv = [args[1], *args[2:]]
    runpy.run_module(args[1], run_name="__main__", alter_sys=True)
else:
    sys.argv = args
    runpy.run_path(args[0], run_name="__main__")
"""


# Free-threaded CPython (PEP 703, 3.13t+): threads run bytecode truly in parallel, so a
# read-modify-write that the GIL serialises almost every time interleaves for real.
# -X gil=0 keeps the GIL off even when a C extension that has not declared free-threading
# support is imported (without it CPython silently turns the GIL back on).
FT_ENV = "INVARIEX_FT_PYTHON"
FT_CANDIDATES = ("python3.15t", "python3.14t", "python3.13t")
FT_NOTE = (
    "free-threaded CPython, GIL forced off (-X gil=0). A crash inside a C extension that has "
    "not declared free-threading support is that extension's limit, not a finding by itself"
)


def is_free_threaded(exe: str, timeout: float = 15.0) -> bool:
    """True when ``exe`` is a CPython built with ``Py_GIL_DISABLED`` (a 't' build)."""
    probe = "import sysconfig; print(sysconfig.get_config_var('Py_GIL_DISABLED'))"
    try:
        out = subprocess.run(
            [exe, "-c", probe], capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0 and out.stdout.strip() == "1"


def find_free_threaded_python(env: dict[str, str] | None = None) -> tuple[str | None, str]:
    """Locate a free-threaded interpreter: (path or None, how it was found or why not).

    Order: ``$INVARIEX_FT_PYTHON`` (point it at a venv's python that has the project's test
    dependencies), the interpreter invariex itself runs on, then ``python3.Nt`` on PATH.
    """
    env = os.environ if env is None else env
    explicit = env.get(FT_ENV, "").strip()
    if explicit:
        exe = shutil.which(explicit) or explicit
        if is_free_threaded(exe):
            return exe, f"${FT_ENV}"
        return None, f"${FT_ENV}={explicit} is not a free-threaded CPython"
    if is_free_threaded(sys.executable):
        return sys.executable, "the interpreter invariex runs on"
    for name in FT_CANDIDATES:
        exe = shutil.which(name)
        if exe and is_free_threaded(exe):
            return exe, f"{name} on PATH"
    return None, (
        "no free-threaded CPython found (install one with `uv python install 3.14t`, then "
        f"set {FT_ENV} to a venv python built on it that has the test dependencies)"
    )


@dataclass
class Plan:
    language: str
    runs: int
    shell: str  # command for one invocation (run `runs` times unless in_process_count)
    env: dict[str, str] = field(default_factory=dict)
    in_process_count: bool = False  # the command repeats itself (go test -count=N)
    detector: str = ""
    note: str = ""
    baseline: str = ""  # unperturbed command; a stressed-only failure is then a finding


def build_plan(
    language: str,
    runs: int = 10,
    command: str = "",
    sources: list[str] | None = None,
    packages: str = "./...",
    test_filter: str = "",
    free_threaded: bool = False,
    interpreter: str | None = None,
) -> Plan:
    """Turn a request into the command(s) to run. Raises ValueError on a bad request.

    ``free_threaded`` (python only) runs the stressed command on ``interpreter``, a
    free-threaded CPython, with the GIL forced off; the baseline runs the same interpreter
    with the GIL forced on, so "passes with the GIL, fails without it" is a lead.
    """
    lang = language.lower()
    if lang == "c++":
        lang = "cpp"
    if lang not in LANGUAGES:
        raise ValueError(f"language must be one of {', '.join(LANGUAGES)}")
    if free_threaded and lang != "python":
        raise ValueError("free_threaded applies to python only")
    if free_threaded and not interpreter:
        raise ValueError("free_threaded needs the free-threaded interpreter to run")
    if not isinstance(runs, int) or isinstance(runs, bool) or not 1 <= runs <= MAX_RUNS:
        raise ValueError(f"runs must be an integer from 1 to {MAX_RUNS}")
    if lang == "go":
        flt = f" -run {shlex.quote(test_filter)}" if test_filter else ""
        pk = " ".join(shlex.quote(p) for p in packages.split()) or "./..."
        return Plan(
            "go",
            runs,
            f"go test -race -count={runs}{flt} {pk}",
            {},
            True,
            "go -race",
            "go test -race; -count repeats each test in one process",
        )
    if lang in ("c", "cpp"):
        if not sources:
            raise ValueError("c/cpp need `sources` (files to compile with -fsanitize=thread)")
        cc = "cc" if lang == "c" else "c++"
        for s in sources:
            if s.startswith("-") or "\n" in s:
                raise ValueError(f"bad source path: {s!r}")
        srcs = " ".join(shlex.quote(s) for s in sources)
        run = command or "./stress_bin"
        sh = f"{cc} -fsanitize=thread -g -O1 -o stress_bin {srcs} -lpthread && {run}"
        return Plan(lang, runs, sh, {"TSAN_OPTIONS": "halt_on_error=0 exitcode=66"}, False, "TSan")
    if lang == "rust":
        run = command or ("cargo +nightly test -Zbuild-std --target x86_64-unknown-linux-gnu")
        return Plan(
            "rust",
            runs,
            run,
            {"RUSTFLAGS": "-Zsanitizer=thread", "TSAN_OPTIONS": "halt_on_error=0 exitcode=66"},
            False,
            "TSan",
            "needs a nightly toolchain with rust-src; not run in this project's CI",
        )
    cmd = command or "-m pytest -x -q"
    parts = shlex.split(cmd)
    if parts and parts[0] in ("python", "python3"):
        parts = parts[1:]
    if not parts:
        raise ValueError("python command is empty")
    # The interpreter invariex runs on: bare `python` may not exist and `python3` may
    # point outside the project's venv.
    py = shlex.quote(interpreter or sys.executable)
    args = [shlex.quote(p) for p in parts]
    if free_threaded:
        sh = " ".join([py, "-X", "gil=0", "-c", shlex.quote(PY_BOOT), *args])
        plain = " ".join([py, "-X", "gil=1", *args])
        return Plan(
            "python",
            runs,
            sh,
            {},
            False,
            "free-threaded (no GIL) + switch interval 1us + random yields",
            FT_NOTE,
            baseline=plain,
        )
    sh = " ".join([py, "-c", shlex.quote(PY_BOOT), *args])
    plain = " ".join([py, *args])
    return Plan(
        "python", runs, sh, {}, False, "switch interval 1us + random yields", baseline=plain
    )


def race_lines(output: str, limit: int = 6) -> list[str]:
    """First lines of detector reports in ``output``."""
    found: list[str] = []
    for line in output.splitlines():
        if any(p.search(line) for p in RACE_PATTERNS):
            found.append(line.strip()[:200])
            if len(found) >= limit:
                break
    return found


def judge(results: list[dict]) -> dict:
    """Combine per-run results into a verdict. Never a clean pass.

    Each result: ``{"returncode": int, "output": str, "timed_out": bool, "seed": int}``.
    Verdicts: race (detector report), flaky (mixed pass and fail), failing (every run
    failed, so not a stress finding), timeout, clean (no failure in N runs: evidence only).
    """
    runs = len(results)
    races = [r for r in results if race_lines(r["output"])]
    fails = [r for r in results if r["returncode"] != 0 and not r.get("timed_out")]
    touts = [r for r in results if r.get("timed_out")]
    if races:
        r = races[0]
        return {
            "verdict": "race",
            "runs": runs,
            "failed": len(fails),
            "detail": f"race detector fired in {len(races)} of {runs} runs",
            "evidence": race_lines(r["output"]),
            "example": r,
        }
    if fails and len(fails) < runs - len(touts):
        r = fails[0]
        return {
            "verdict": "flaky",
            "runs": runs,
            "failed": len(fails),
            "detail": f"failed in {len(fails)} of {runs} runs and passed in the rest",
            "example": r,
        }
    if fails and not touts and all(r.get("baseline_passed") for r in fails):
        return {
            "verdict": "flaky",
            "runs": runs,
            "failed": len(fails),
            "detail": (f"passes unperturbed but failed in all {len(fails)} stressed runs"),
            "example": fails[0],
        }
    if fails and not touts:
        return {
            "verdict": "failing",
            "runs": runs,
            "failed": len(fails),
            "detail": "every run failed, so this is not a stress finding; fix the command first",
            "example": fails[0],
        }
    if touts:
        return {
            "verdict": "timeout",
            "runs": runs,
            "failed": len(fails),
            "detail": f"{len(touts)} of {runs} runs hit the time limit (hang or too slow)",
            "example": touts[0],
        }
    return {"verdict": "clean", "runs": runs, "failed": 0, "detail": "no failure observed"}
