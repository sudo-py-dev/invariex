"""Check-then-act across an ``await``: a check and the act it guards with a yield between.

In asyncio, JS and Rust async code a task only gives up control at an ``await``. A check
of shared state, an ``await``, then a write to that state means another task can change
the state in the gap, so the check may no longer hold when the write happens.

Python is analysed through the AST: inside an ``async def``, a read of shared state
(``self.x``, ``self.x[k]``, a module-level name) in an ``if``/``while``/``assert`` test or
a simple assignment, followed later in source order by an ``await`` and then a write to
the same state, with no ``async with <lock>`` holding across both. JS/TS and Rust use a
line heuristic with the same shape inside a 30 line window, cancelled by a lock call
between check and write. Both are leads: they do not know whether another task can
actually run in the gap.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass

WINDOW = 30


@dataclass
class AsyncRace:
    function: str
    state: str
    check_line: int
    await_line: int
    write_line: int

    def text(self) -> str:
        return (
            f"{self.function}: {self.state} checked at line {self.check_line}, await at line "
            f"{self.await_line}, then written at line {self.write_line}"
        )


def _state_of(node: ast.AST, module_names: set[str]) -> str | None:
    """The shared-state expression ``node`` reads or writes (self.x, self.x[k] -> self.x)."""
    while isinstance(node, ast.Subscript):
        node = node.value
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    ):
        return f"self.{node.attr}"
    if isinstance(node, ast.Name) and node.id in module_names:
        return node.id
    return None


def _reads(expr: ast.AST, module_names: set[str]) -> set[str]:
    out = set()
    for n in ast.walk(expr):
        if isinstance(n, (ast.Attribute, ast.Subscript, ast.Name)) and isinstance(
            getattr(n, "ctx", None), ast.Load
        ):
            if s := _state_of(n, module_names):
                out.add(s)
    return out


class _Events(ast.NodeVisitor):
    """Source-order events inside one async function: check, await, write, lock span."""

    def __init__(self, module_names: set[str]) -> None:
        self.m = module_names
        self.events: list[tuple[str, str, int, tuple[int, ...]]] = []
        self.locks: list[int] = []
        self._lock_id = 0

    def _add(self, kind: str, state: str, line: int) -> None:
        self.events.append((kind, state, line, tuple(self.locks)))

    def _check(self, test: ast.AST) -> None:
        for s in _reads(test, self.m):
            self._add("check", s, test.lineno)

    def visit_If(self, node: ast.If) -> None:
        self._check(node.test)
        self.generic_visit(node)

    visit_While = visit_If  # type: ignore[assignment]

    def visit_Assert(self, node: ast.Assert) -> None:
        # An assert states a precondition and fails loudly when another task broke it;
        # it is not the silent check of a check-then-act.
        self.visit(node.test)

    def visit_Await(self, node: ast.Await) -> None:
        self.generic_visit(node)
        self._add("await", "", node.lineno)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        self._lock_id += 1
        for item in node.items:
            self.visit(item.context_expr)
        self.locks.append(self._lock_id)
        for s in node.body:
            self.visit(s)
        self.locks.pop()

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        for t in node.targets:
            if s := _state_of(t, self.m):
                self._add("write", s, node.lineno)
            else:
                for r in _reads(node.value, self.m):  # local copy of shared state
                    self._add("check", r, node.lineno)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self.visit(node.value)
        if s := _state_of(node.target, self.m):
            self._add("write", s, node.lineno)

    def visit_Call(self, node: ast.Call) -> None:
        f = node.func
        if isinstance(f, ast.Attribute) and f.attr in {
            "append", "add", "pop", "remove", "update", "clear", "extend", "insert", "discard",
            "setdefault", "popitem",
        }:  # fmt: skip
            if s := _state_of(f.value, self.m):
                self._add("write", s, node.lineno)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.AST) -> None:
        return

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_Lambda = visit_FunctionDef


def analyze_python(text: str) -> list[AsyncRace]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    names = {
        t.id
        for n in tree.body
        if isinstance(n, ast.Assign)
        for t in n.targets
        if isinstance(t, ast.Name)
    }
    out: list[AsyncRace] = []
    for fn in (n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)):
        ev = _Events(names)
        for s in fn.body:
            ev.visit(s)
        seen: set[tuple[str, int]] = set()
        for i, (kind, state, line, locks) in enumerate(ev.events):
            if kind != "check":
                continue
            await_line = None
            for k2, s2, l2, locks2 in ev.events[i + 1 :]:
                if k2 == "await" and await_line is None and l2 >= line:
                    await_line = l2
                elif k2 == "check" and s2 == state and await_line is not None and l2 > await_line:
                    break  # re-checked after the await (double-checked): the act is fresh
                elif k2 == "write" and s2 == state and await_line is not None:
                    if set(locks) & set(locks2):
                        break  # one async lock spans the check, the await and the write
                    if (state, l2) not in seen:
                        seen.add((state, l2))
                        out.append(AsyncRace(fn.name, state, line, await_line, l2))
                    break
    return out


_JS_FUNC = re.compile(r"\basync\b")
_AWAIT = re.compile(r"\bawait\b|\.await\b")
_LOCKCALL = re.compile(r"\b(runExclusive|acquire|mutex\.lock|\.lock\(\)\.await|withLock|lock\.)")
_CHECK = re.compile(r"^\s*(?:\}\s*else\s*)?(?:if|while)\b[^\n]*")
_CHAIN = r"[A-Za-z_][\w]*(?:(?:\.|->|::)[A-Za-z_]\w*|\[[^\]\n]+\]|\(\)\.unwrap\(\))*"


def analyze_c_like(text: str) -> list[AsyncRace]:
    """JS/TS and Rust: line heuristic with the same check, await, write shape."""
    lines = text.splitlines()
    if not any(_JS_FUNC.search(ln) for ln in lines):
        return []
    out: list[AsyncRace] = []
    for i, ln in enumerate(lines):
        if not _CHECK.match(ln):
            continue
        states = {re.sub(r"\.unwrap\(\)|\(\)", "", m) for m in re.findall(_CHAIN, ln)}
        states = {s for s in states if "." in s or "[" in s or "->" in s}
        # Rust: state.lock().unwrap().stock -> state.lock.stock; compare on the field name.
        for s in states:
            field = re.split(r"[.\[>]+", s.rstrip("]"))[-1].rstrip("]")
            await_line = None
            for j in range(i, min(len(lines), i + WINDOW)):
                if j > i and _LOCKCALL.search(lines[j]) and "unwrap" not in lines[j]:
                    break  # a lock taken after the check: assume it covers the act
                if _AWAIT.search(lines[j]) and await_line is None:
                    await_line = j + 1
                    continue
                if await_line is None:
                    continue
                wr = re.search(
                    rf"{re.escape(field)}\]?\s*(?:[-+*/]?=(?!=)|\.(?:push|insert|remove|pop|set)\()",
                    lines[j],
                )
                if wr:
                    out.append(AsyncRace("async fn", s, i + 1, await_line, j + 1))
                    break
    return out
