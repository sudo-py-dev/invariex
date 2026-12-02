"""The Anthropic Messages API tool-use loop."""

from __future__ import annotations

import json
from typing import Any

from ..tools import ANTHROPIC_TOOL_SCHEMAS, Tool, registry
from .base import InvestigationResult, PatchSpec, ReproSpec
from .prompts import SYSTEM_PROMPT


class ClaudeAgent:
    """Drives Claude through the invariex tool-use loop over one target."""

    def __init__(self, workdir: str, model: str, *, api_key: str, max_steps: int = 40) -> None:
        self.workdir = workdir
        self.model = model
        self.max_steps = max_steps
        self.tools: dict[str, Tool] = {name: cls(workdir) for name, cls in registry.items()}
        ANTHROPIC_TOOL_SCHEMAS.refresh()
        try:
            import anthropic  # type: ignore
        except ImportError as e:  # pragma: no cover - env dependent
            raise RuntimeError("install the 'anthropic' package to use ClaudeAgent") from e
        self._client = anthropic.Anthropic(api_key=api_key)

    def investigate(self, target: str, hint: str) -> InvestigationResult:  # pragma: no cover
        out = InvestigationResult()
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": (
                    f"Target module: {target}\nUser hint: {hint}\n\n"
                    "Infer the intended behavior, model it, check it, and — if you "
                    "find a real divergence — prove it with a failing test and fix it."
                ),
            }
        ]
        last_test_path = ""
        for _ in range(self.max_steps):
            resp = self._client.messages.create(
                model=self.model,
                max_tokens=4096,
                system=SYSTEM_PROMPT,
                tools=list(ANTHROPIC_TOOL_SCHEMAS),
                messages=messages,
            )
            messages.append({"role": "assistant", "content": resp.content})
            tool_uses = [b for b in resp.content if getattr(b, "type", None) == "tool_use"]
            if not tool_uses:
                break
            results = []
            for tu in tool_uses:
                tool = self.tools.get(tu.name)
                if tool is None:
                    payload = {"ok": False, "content": f"unknown tool {tu.name}"}
                else:
                    r = tool.run(**tu.input)
                    payload = {"ok": r.ok, "content": r.content, "data": r.data}
                    if r.data and r.data.get("ok") is False and "trace" in r.data:
                        out.counterexample = r.data
                    if tu.name == "write_patch" and r.ok and r.data:
                        out.patch = PatchSpec(r.data["path"], r.data.get("fixed_spec_module", ""))
                    if tu.name == "run_differential" and r.data:
                        out.validation = r.data
                    if tu.name == "write_test" and r.ok:
                        last_test_path = str(tu.input.get("path", ""))
                    if tu.name == "run_test" and r.data and r.data.get("passed") is False:
                        # A claim only: the orchestrator re-runs it before believing it.
                        out.repro = ReproSpec(str(tu.input.get("command", "")), last_test_path)
                out.transcript.append({"tool": tu.name, "input": tu.input, "out": payload})
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": tu.id,
                        "content": json.dumps(payload)[:8000],
                    }
                )
            messages.append({"role": "user", "content": results})
        return out
