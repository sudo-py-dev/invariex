"""Filesystem TOCTOU across executor hops: a stat in one hop, the open in a later one.

The bug shape: an async handler stats a path in one ``await loop.run_in_executor(...)``
call and uses the result (``st.st_size`` for a Content-Length, ``st.st_mtime`` for an
ETag), then opens the same path in a *second* executor hop (or sends it). Between the
two hops the file can be replaced, so the bytes sent no longer match the metadata the
client was promised: truncated or shifted content, or a different file entirely.

aiohttp 3.11.9 is the reference: ``FileResponse.prepare`` awaited
``self._get_file_path_stat_encoding`` in one executor hop, built the ETag and size from
that ``st``, and only later awaited ``file_path.open`` in a second hop
(aio-libs/aiohttp#10113). The 3.11.10 fix stats and opens in one executor call, so the
metadata and the file object come from the same hop and read as clean here.

Detection is static and per file, AST-based. In one async function:

1. find awaited ``run_in_executor`` hops; a hop *produces a stat* when one of the names
   it assigns is later read through a ``.st_*`` attribute (st_size, st_mtime, ...);
2. report when a *different, later* awaited hop opens a path (an ``X.open(...)``
   argument) or sends one.

Limits, stated so a hit is read as a lead: Python only; same-function flow only (a stat
produced in one method and opened in another is missed); a hop whose result is a stat is
inferred from ``.st_*`` attribute use, not types; code that re-validates after the open
is a false lead. The fix pattern (one hop for stat plus open, or fstat on the open
descriptor) reads as clean, which is exactly what the regression benchmark's
pass-on-fixed leg asserts.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass


@dataclass
class FsToctouReport:
    function: str
    stat_line: int
    open_line: int

    def text(self) -> str:
        return (
            f"{self.function} stats a path in one executor hop (line {self.stat_line}) "
            f"and opens or sends it in a later one (line {self.open_line}): "
            "a replaced file changes size or content between check and use"
        )


def _executor_hops(fn: ast.AsyncFunctionDef) -> list[tuple[int, ast.Await, set[str]]]:
    """(line, await node, assigned names) for awaited run_in_executor / sendfile calls."""
    hops = []
    for node in ast.walk(fn):
        await_node = None
        assigned: set[str] = set()
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Await):
            await_node = node.value
            for t in node.targets:
                assigned |= {n.id for n in ast.walk(t) if isinstance(n, ast.Name)}
        elif isinstance(node, ast.Await):
            await_node = node
        if await_node is None:
            continue
        call = await_node.value
        if not (
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr in ("run_in_executor", "sendfile")
        ):
            continue
        hops.append((node.lineno, await_node, assigned))
    return hops


def _stat_produced(fn: ast.AsyncFunctionDef, names: set[str]) -> bool:
    """True when any of ``names`` is read through a .st_* attribute in the function."""
    for node in ast.walk(fn):
        if (
            isinstance(node, ast.Attribute)
            and node.attr.startswith("st_")
            and isinstance(node.value, ast.Name)
            and node.value.id in names
        ):
            return True
    return False


def _opens_path(await_node: ast.Await) -> bool:
    """True when this awaited hop opens a path (``X.open(...)`` among its arguments).

    ``sendfile`` itself is not flagged: it acts on an already-open descriptor, so it is
    safe exactly when the open happened in the stat's own hop (the fix pattern).
    """
    call = await_node.value
    assert isinstance(call, ast.Call)
    for arg in call.args:
        if isinstance(arg, ast.Attribute) and arg.attr == "open":
            return True
        if isinstance(arg, ast.Name) and arg.id in ("open",):
            return True
    return False


def analyze_source(text: str) -> list[FsToctouReport]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    reports: list[FsToctouReport] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.AsyncFunctionDef):
            continue
        hops = _executor_hops(node)
        stat_hops = [(line, names) for line, _, names in hops if _stat_produced(node, names)]
        if not stat_hops:
            continue
        first_stat = min(line for line, _ in stat_hops)
        stat_names = set().union(*(names for _, names in stat_hops))
        for line, await_node, assigned in hops:
            if line <= first_stat or assigned & stat_names:
                continue
            if _opens_path(await_node):
                reports.append(FsToctouReport(node.name, first_stat, line))
                break
    return reports
