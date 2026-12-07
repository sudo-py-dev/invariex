"""The Anthropic Messages API tool-use loop."""

from __future__ import annotations

import json
from typing import Any

from ..sandbox import SandboxPolicy
from ..tools import ANTHROPIC_TOOL_SCHEMAS, Tool, ToolResult, registry
from .base import Collector, InvestigationResult
from .prompts import SYSTEM_PROMPT

LOG_REVISION = {
    "name": "log_revision",
    "description": (
        "Log that you are revising the model (it misread the code, or the differential "
        "test showed a mismatch). Call it before every revision. The budget is limited; "
        "when it is exhausted, stop and report what you have."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "reason": {"type": "string", "description": "Why the model is being revised."},
            "spec_module": {"type": "string", "description": "Model module being revised."},
        },
        "required": ["reason"],
    },
}


MAX_RESULT_CHARS = 8000


def _payload_json(payload: dict[str, Any], limit: int = MAX_RESULT_CHARS) -> str:
    """Tool result as JSON the model can parse, at most ``limit`` characters.

    Tool data may hold sets, paths or other non-JSON values (``default=str``). When the
    result is too long, ``data`` is dropped first and then ``content`` is cut, so the
    text stays valid JSON instead of a string sliced mid-token.
    """
    text = json.dumps(payload, default=str)
    if len(text) <= limit:
        return text
    slim = {k: v for k, v in payload.items() if k != "data"}
    slim["truncated"] = True
    text = json.dumps(slim, default=str)
    if len(text) <= limit:
        return text
    content = str(slim.get("content", ""))
    while len(text) > limit and content:
        # Escaping can make the JSON longer than the text; cut until it fits.
        content = content[: max(0, len(content) - (len(text) - limit) - 16)]
        slim["content"] = content + " ...[truncated]"
        text = json.dumps(slim, default=str)
    return text


class ClaudeAgent:
    """Drives Claude through the invariex tool-use loop over one target."""

    def __init__(
        self,
        workdir: str,
        model: str,
        *,
        api_key: str,
        max_steps: int = 40,
        max_revisions: int = 5,
        max_leads: int = 5,
        policy: SandboxPolicy | None = None,
    ) -> None:
        self.workdir = workdir
        self.max_revisions = max_revisions
        self.max_leads = max_leads
        self.model = model
        self.max_steps = max_steps
        self.tools: dict[str, Tool] = {name: cls(workdir, policy) for name, cls in registry.items()}
        ANTHROPIC_TOOL_SCHEMAS.refresh()
        try:
            import anthropic  # type: ignore
        except ImportError as e:  # pragma: no cover - env dependent
            raise RuntimeError("install the 'anthropic' package to use ClaudeAgent") from e
        self._client = anthropic.Anthropic(api_key=api_key)

    def investigate(self, target: str, hint: str) -> InvestigationResult:  # pragma: no cover
        col = Collector(self.max_revisions, self.max_leads)
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": (
                    f"Target module: {target}\nUser hint: {hint}\n\n"
                    "Infer the intended behavior, model it, check it, and, if you "
                    "find a real divergence, prove it with a failing test and fix it."
                ),
            }
        ]
        for _ in range(self.max_steps):
            resp = self._client.messages.create(
                model=self.model,
                max_tokens=4096,
                system=SYSTEM_PROMPT,
                tools=[*ANTHROPIC_TOOL_SCHEMAS, LOG_REVISION],
                messages=messages,
            )
            messages.append({"role": "assistant", "content": resp.content})
            tool_uses = [b for b in resp.content if getattr(b, "type", None) == "tool_use"]
            if not tool_uses:
                break
            results = []
            for tu in tool_uses:
                if tu.name == LOG_REVISION["name"]:
                    allowed, msg = col.log_revision(
                        str(tu.input.get("reason", "")), str(tu.input.get("spec_module", ""))
                    )
                    payload = {"ok": allowed, "content": msg}
                elif (tool := self.tools.get(tu.name)) is None:
                    payload = {"ok": False, "content": f"unknown tool {tu.name}"}
                else:
                    try:
                        r = tool.run(**tu.input)
                    except TypeError as e:  # malformed tool arguments from the model
                        r = ToolResult(False, f"bad arguments for {tu.name}: {e}")
                    except Exception as e:  # a tool bug must not end a paid scan midway
                        r = ToolResult(False, f"{tu.name} failed: {type(e).__name__}: {e}")
                    payload = {"ok": r.ok, "content": r.content, "data": r.data}
                    col.observe(tu.name, tu.input, r.ok, r.data)
                col.transcript.append({"tool": tu.name, "input": tu.input, "out": payload})
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": tu.id,
                        "content": _payload_json(payload),
                    }
                )
            messages.append({"role": "user", "content": results})
        return col.result()
