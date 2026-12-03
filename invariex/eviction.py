"""Eviction versus in-flight use: a container that disposes entries it also hands out.

The bug shape: a bounded container stores shared resources and disposes them on
eviction (``RecentlyUsedContainer(size, dispose_func=lambda p: p.close())``), while a
method on the same object hands those entries to callers (``return self.pools.get(k)``).
A caller can still be using an entry when the container evicts and closes it. urllib3
1.26.15 is the reference: ``PoolManager.pools`` evicted closed connection pools that
in-flight requests were using; the 1.26.16 fix removed the disposal callback.

Detection is static and per file, built on :mod:`invariex.lifecycle`: for every
disposal site with a known container, the analyzer looks for a *handout* - a function
that returns the result of ``self.<container>.get(...)`` / ``self.<container>[k]``,
directly or through a same-function local alias. Disposal plus handout on the same
container is the report.

Limits, stated so a hit is read as a lead: Python only; the handout search is
intra-function (an entry returned through a helper is missed); whether another thread
or task can actually hold the entry at eviction time is unproven; a container whose
entries are never shared is a false lead. The fix pattern (drop the disposal, finalize
in the resource's own module) reads as clean, which is exactly what the regression
benchmark's pass-on-fixed leg asserts.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass

from .lifecycle import extract


@dataclass
class EvictionReport:
    container: str
    dispose_line: int
    handout_line: int
    function: str

    def text(self) -> str:
        return (
            f"self.{self.container} disposes entries on eviction (line {self.dispose_line}) "
            f"but {self.function} hands them to callers (line {self.handout_line}): "
            "an evicted entry can still be in use"
        )


def _is_container_attr(node: ast.AST, container: str) -> bool:
    """The attribute self.<container> itself."""
    return (
        isinstance(node, ast.Attribute)
        and node.attr == container
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    )


def _is_container_read(value: ast.AST, container: str) -> bool:
    """A read of an entry: self.<container>.method(k), self.<container>[k], or bare."""
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute):
        return _is_container_attr(value.func.value, container)
    if isinstance(value, ast.Subscript):
        return _is_container_attr(value.value, container)
    return _is_container_attr(value, container)


def _container_aliases(fn: ast.AST, container: str) -> dict[str, int]:
    """Locals bound from a read of self.<container>, name -> line."""
    lines: dict[str, int] = {}
    for node in ast.walk(fn):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and _is_container_read(node.value, container)
        ):
            lines[node.targets[0].id] = node.lineno
    return lines


def _handouts(tree: ast.AST, container: str) -> list[tuple[int, str]]:
    """(line, function) where a function returns an entry of self.<container>."""
    out: list[tuple[int, str]] = []
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        aliases = _container_aliases(fn, container)
        for node in ast.walk(fn):
            if not isinstance(node, ast.Return) or node.value is None:
                continue
            v = node.value
            if _is_container_read(v, container) or (isinstance(v, ast.Name) and v.id in aliases):
                out.append((node.lineno, fn.name))
                break
    return out


def analyze_source(text: str) -> list[EvictionReport]:
    """One report per (container, handout function): disposal plus handout."""
    facts = extract(text)
    containers = {d.container: d for d in facts.disposals if d.container}
    if not containers:
        return []
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    out: list[EvictionReport] = []
    for container, disposal in containers.items():
        for line, fn in _handouts(tree, container):
            out.append(EvictionReport(container, disposal.line, line, fn))
    return out
