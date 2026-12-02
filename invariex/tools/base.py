"""Tool framework: a registry of agent tools and their Anthropic schemas."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

from ..sandbox import SandboxPolicy


@dataclass
class ToolResult:
    ok: bool
    content: str
    data: dict[str, Any] | None = None


class Tool:
    """Base class. Subclasses set name/description/input_schema and run()."""

    name: ClassVar[str] = ""
    description: ClassVar[str] = ""
    input_schema: ClassVar[dict[str, Any]] = {"type": "object", "properties": {}}

    def __init__(self, workdir: str, policy: SandboxPolicy | None = None) -> None:
        self.workdir = workdir
        # Everything that executes code goes through this policy (see invariex.sandbox).
        self.policy = policy or SandboxPolicy.from_env()

    def run(self, **kwargs: Any) -> ToolResult:  # pragma: no cover - interface
        raise NotImplementedError

    @classmethod
    def schema(cls) -> dict[str, Any]:
        """Anthropic tool-use schema for this tool."""
        return {
            "name": cls.name,
            "description": cls.description,
            "input_schema": cls.input_schema,
        }


# Populated at import time by tools/__init__ importing the concrete classes.
registry: dict[str, type[Tool]] = {}


def register(cls: type[Tool]) -> type[Tool]:
    registry[cls.name] = cls
    return cls


def _schemas() -> list[dict[str, Any]]:
    return [cls.schema() for cls in registry.values()]


# Note: ANTHROPIC_TOOL_SCHEMAS is a function-like snapshot, filled lazily.
class _SchemaList(list):
    def refresh(self) -> _SchemaList:
        self.clear()
        self.extend(_schemas())
        return self


ANTHROPIC_TOOL_SCHEMAS = _SchemaList()
