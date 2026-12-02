"""Agent tools exposed to the LLM in the tool-use loop.

These mirror the design doc's tool list: read_file, grep, write_lean,
lean_build, run_check, write_test, run_test, write_patch, plus run_differential
run_linearizability, run_http_race, run_with_faults, run_stress and run_isolation.
Each is a thin,
sandbox-aware wrapper that returns structured results the agent can act on.
"""

from .backends import RunTlc, RunZ3
from .base import ANTHROPIC_TOOL_SCHEMAS, Tool, ToolResult, registry
from .crash import RunCrashPoints
from .differential import RunDifferential
from .faults import RunWithFaults
from .fs import Grep, ReadFile, WriteFile
from .harness import ScaffoldRepro
from .history import MineHistory
from .http_race import RunHttpRace
from .isolation import RunIsolation
from .lean import LeanBuild, RunCheck, WriteLean
from .linearizability import RunLinearizability
from .mining import MineInvariants
from .repro import RunTest, WritePatch, WriteTest
from .sanity import CheckModelSanity
from .simulate import RunSimulation
from .stress import RunStress
from .targets import FindTargets
from .variants import FindVariants

__all__ = [
    "ANTHROPIC_TOOL_SCHEMAS",
    "CheckModelSanity",
    "FindTargets",
    "FindVariants",
    "Grep",
    "LeanBuild",
    "MineHistory",
    "MineInvariants",
    "ReadFile",
    "RunCheck",
    "RunCrashPoints",
    "RunDifferential",
    "RunHttpRace",
    "RunIsolation",
    "RunLinearizability",
    "RunSimulation",
    "RunStress",
    "RunTest",
    "RunTlc",
    "RunWithFaults",
    "RunZ3",
    "ScaffoldRepro",
    "Tool",
    "ToolResult",
    "WriteFile",
    "WriteLean",
    "WritePatch",
    "WriteTest",
    "registry",
]
