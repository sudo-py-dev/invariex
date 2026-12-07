"""Check-then-create without a lock: the lazy singleton (Python, from the AST).

    _client = None
    def get_client():
        global _client
        if _client is None:
            _client = make_client()      # two threads can both get here
        return _client

Two threads can both see `None`, both build the object, and one result is dropped, or one
thread uses a half-built object. The same shape appears as `if cls._inst is None:
cls._inst = cls()` and `if self._conn is None: self._conn = connect()`.

Reported only in a file that uses threads (imports `threading`, `concurrent.futures`,
`multiprocessing.pool` or `multiprocessing.dummy`, or starts a `Thread`), when the
assignment is not under a lock. Correct double-checked locking (a second `is None` test
inside `with lock:`) is not reported. A lock held by a caller in another file is invisible,
and a file that creates the object once at import time is not told apart, so this is a lead.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass

_LOCK_NAME = re.compile(r"lock|mutex|monitor", re.IGNORECASE)
_THREAD_MODULES = ("threading", "concurrent.futures", "multiprocessing.pool",
                   "multiprocessing.dummy", "_thread")  # fmt: skip
_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass
class LazyInit:
    name: str
    line: int
    function: str

    def text(self) -> str:
        return (
            f"{self.name} is created lazily in {self.function}() at line {self.line} "
            "with no lock: two threads can both see it unset and both create it"
        )


def _uses_threads(tree: ast.AST) -> bool:
    for n in ast.walk(tree):
        if isinstance(n, ast.Import) and any(a.name.startswith(_THREAD_MODULES) for a in n.names):
            return True
        if isinstance(n, ast.ImportFrom) and (n.module or "").startswith(_THREAD_MODULES):
            return True
    return False


def _unset_test(test: ast.expr) -> str | None:
    """The state text when `test` asks whether it is unset: `X is None`, `not X`, ..."""
    if isinstance(test, ast.BoolOp):
        for v in test.values:
            if (r := _unset_test(v)) is not None:
                return r
        return None
    if (
        isinstance(test, ast.Compare)
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.Is)
        and isinstance(test.comparators[0], ast.Constant)
        and test.comparators[0].value is None
    ):
        return ast.unparse(test.left)
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return ast.unparse(test.operand)
    return None


def _is_state(text: str, declared: set[str]) -> bool:
    if text in declared:
        return True
    head, _, rest = text.partition(".")
    return (bool(rest) and head in {"cls", "self"}) or (bool(rest) and head[:1].isupper())


_LOCK_FACTORIES = {"Lock", "RLock", "Condition", "Semaphore", "BoundedSemaphore"}


def _lock_names(tree: ast.AST) -> set[str]:
    """Names assigned from a lock factory anywhere in the file (`lk = threading.Lock()`)."""
    out: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call):
            f = n.value.func
            if (
                f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            ) in _LOCK_FACTORIES:
                out.update(ast.unparse(t) for t in n.targets)
    return out


def _is_lock(expr: ast.expr, known: frozenset[str]) -> bool:
    if isinstance(expr, ast.Call):
        return _is_lock(expr.func, known)
    text = ast.unparse(expr)
    return text in known or bool(_LOCK_NAME.search(text.rsplit(".", 1)[-1]))


def _builds_object(value: ast.expr) -> bool:
    """A call or a collection display: not a flag or counter (`self.closed = True`)."""
    return isinstance(value, (ast.Call, ast.Dict, ast.List, ast.Set, ast.ListComp, ast.DictComp))


def _assigns(
    body: list[ast.stmt], state: str, held: bool, known: frozenset[str]
) -> list[tuple[int, bool]]:
    """(line, held) of each assignment to `state` in a block, with a lock-aware walk."""
    out: list[tuple[int, bool]] = []
    for s in body:
        if isinstance(s, (*_FUNCS, ast.ClassDef)):
            continue
        if isinstance(s, (ast.With, ast.AsyncWith)):
            inner = held or any(_is_lock(i.context_expr, known) for i in s.items)
            out += _assigns(s.body, state, inner, known)
            continue
        if (
            isinstance(s, ast.Assign)
            and any(ast.unparse(t) == state for t in s.targets)
            and _builds_object(s.value)
        ):
            out.append((s.lineno, held))
        elif (
            isinstance(s, ast.AnnAssign)
            and ast.unparse(s.target) == state
            and s.value is not None
            and _builds_object(s.value)
        ):
            out.append((s.lineno, held))
        for f in ("body", "orelse", "finalbody"):
            sub = getattr(s, f, None)
            if isinstance(sub, list):
                out += _assigns(sub, state, held, known)
        for h in getattr(s, "handlers", []):
            out += _assigns(h.body, state, held, known)
    return out


def _rechecked(body: list[ast.stmt], state: str, known: frozenset[str]) -> bool:
    """Double-checked locking: a `with lock:` in the body re-tests the same state."""
    if any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "acquire"
        for s in body
        for n in ast.walk(s)
    ):
        return True  # lock.acquire() ... try/finally release(): treated as guarded
    for s in body:
        if isinstance(s, (ast.With, ast.AsyncWith)) and any(
            _is_lock(i.context_expr, known) for i in s.items
        ):
            for n in ast.walk(s):
                if isinstance(n, ast.If) and _unset_test(n.test) == state:
                    return True
    return False


def analyze_source(text: str) -> list[LazyInit]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    if not _uses_threads(tree):
        return []
    known = frozenset(_lock_names(tree))
    found: list[LazyInit] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, _FUNCS):
            continue
        declared = {n for g in ast.walk(fn) if isinstance(g, ast.Global) for n in g.names}
        if fn.name == "__init__":
            continue
        stack: list[tuple[list[ast.stmt], bool]] = [(fn.body, False)]
        while stack:
            body, held = stack.pop()
            for s in body:
                if isinstance(s, (*_FUNCS, ast.ClassDef)):
                    continue
                if isinstance(s, (ast.With, ast.AsyncWith)):
                    stack.append(
                        (s.body, held or any(_is_lock(i.context_expr, known) for i in s.items))
                    )
                    continue
                if isinstance(s, ast.If) and not held:
                    state = _unset_test(s.test)
                    if state and _rechecked(s.body, state, known):
                        continue  # double-checked locking: the inner test is the real one
                    if state and _is_state(state, declared):
                        bare = [ln for ln, h in _assigns(s.body, state, False, known) if not h]
                        if bare:
                            found.append(LazyInit(state, bare[0], fn.name))
                for f in ("body", "orelse", "finalbody"):
                    sub = getattr(s, f, None)
                    if isinstance(sub, list):
                        stack.append((sub, held))
                for h in getattr(s, "handlers", []):
                    stack.append((h.body, held))
    uniq = {(i.name, i.line): i for i in found}
    return sorted(uniq.values(), key=lambda i: i.line)
