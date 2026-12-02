"""check_model_sanity: is an OK from the checker meaningful?"""

from __future__ import annotations

from ..runner import RunnerError, is_builtin, sanity_module
from ..sandbox import SandboxUnavailable
from .base import Tool, ToolResult, register


@register
class CheckModelSanity(Tool):
    name = "check_model_sanity"
    description = (
        "Vacuity and mutation checks on a model: is the invariant false at the start, do ops "
        "and faults ever change state or fire, and does removing any single op ever change the "
        "verdict. Run it before trusting an OK, and fix or report a SUSPECT model."
    )
    input_schema = {
        "type": "object",
        "properties": {"spec_module": {"type": "string", "description": "Module exposing MODEL."}},
        "required": ["spec_module"],
    }

    def run(self, spec_module: str) -> ToolResult:
        from ..sanity import format_report

        try:
            if is_builtin(spec_module):
                from ..sanity import sanity_check
                from ..specs import load_model

                data = sanity_check(load_model(spec_module)).to_dict()
            else:
                data = sanity_module(spec_module, self.workdir, self.policy)
        except SandboxUnavailable as e:
            return ToolResult(False, f"refusing to run untrusted model code: {e}")
        except (RunnerError, ImportError, ValueError) as e:
            return ToolResult(False, f"cannot check {spec_module}: {e}")
        from ..sanity import SanityReport

        rep = SanityReport(
            issues=data["issues"],
            mutants_total=data["mutants_total"],
            mutants_killed=data["mutants_killed"],
            survivors=data["survivors"],
            mutation_skipped=data["mutation_skipped"],
            baseline=data["baseline"],
        )
        return ToolResult(True, format_report(rep), {"sanity": data})
