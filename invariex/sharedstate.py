"""Unsynchronized read-modify-write on state that threads share (Python, from the AST).

`lockdiscipline` finds a field that is guarded in one place and bare in another. It says
nothing when no code ever takes a lock, which is the most common shape of the bug: a
counter bumped from several threads with nothing around it. This engine covers that.

It finds the functions that run on another thread (`Thread(target=f)`, a `Thread`
subclass's `run`, `executor.submit(f)`, `pool.map(f, ...)`, `asyncio.to_thread(f)`,
`loop.run_in_executor(None, f)`), follows same-file calls from them, and reports a
read-modify-write that is not under a lock:

- a module global: `count += 1` after `global count`, `total = total + x`, `D[k] += 1`;
- an instance field: `self.n += 1`, `self.n = self.n + 1`, `self.d[k] = self.d.get(k, 0) + 1`.

Reported only when two threads can really run it: the target is started in a loop or
comprehension, started more than once, started with `map`, or the same state is also
written by code that does not run on that thread. One thread that is the only writer is
not a race.

Limits, so a hit is read as a lead and a miss is not read as clean: same file only (a
target or a helper in another module is not followed), names are matched, not types, a lock
held by a caller outside the file or by a decorator is invisible, and an `acquire()` anywhere
in a function marks the whole function guarded. Lists and dicts mutated with one call
(`items.append(x)`) are not reported: a single such call is atomic in CPython.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass

_LOCK_NAME = re.compile(r"lock|mutex|monitor|sem", re.IGNORECASE)
_LOCK_FACTORIES = {"Lock", "RLock", "Condition", "Semaphore", "BoundedSemaphore"}
_POOL_NAME = re.compile(r"pool|executor", re.IGNORECASE)
_SPAWN_ATTRS = {"submit", "apply_async", "start_new_thread"}
_MAP_ATTRS = {"map", "starmap", "imap", "imap_unordered", "map_async"}
_LOOPS = (ast.For, ast.While, ast.AsyncFor, ast.ListComp, ast.SetComp, ast.DictComp,
          ast.GeneratorExp)  # fmt: skip
_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass
class SharedStateIssue:
    kind: str  # "global" or "field"
    name: str
    line: int
    function: str
    why: str  # how two threads can run it

    def text(self) -> str:
        what = f"global {self.name}" if self.kind == "global" else self.name
        return (
            f"{what} is read and written without a lock in {self.function}() at line "
            f"{self.line}, which {self.why}"
        )


@dataclass
class _Spawn:
    target: ast.expr
    cls: str | None  # enclosing class of the spawn call
    multiple: bool


def _call_name(node: ast.Call) -> str:
    f = node.func
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def _receiver(node: ast.Call) -> str:
    f = node.func
    return ast.unparse(f.value) if isinstance(f, ast.Attribute) else ""


def _is_lock_expr(expr: ast.expr, lock_names: set[str]) -> bool:
    text = ast.unparse(expr)
    if isinstance(expr, ast.Call):
        return _call_name(expr) in _LOCK_FACTORIES or _is_lock_expr(expr.func, lock_names)
    return text in lock_names or bool(_LOCK_NAME.search(text.rsplit(".", 1)[-1]))


class _Collector(ast.NodeVisitor):
    def __init__(self) -> None:
        self.funcs: dict[str, ast.AST] = {}  # "f" or "Cls.m"
        self.class_of: dict[str, str] = {}
        self.globals_: set[str] = set()
        self.lock_names: set[str] = set()
        self.spawns: list[_Spawn] = []
        self.thread_classes: dict[str, ast.AST] = {}
        self._cls: list[str] = []
        self._loop = 0

    def visit_Module(self, node: ast.Module) -> None:
        for s in node.body:
            for t in s.targets if isinstance(s, ast.Assign) else [getattr(s, "target", None)]:
                if isinstance(t, ast.Name):
                    self.globals_.add(t.id)
                    value = getattr(s, "value", None)
                    if isinstance(value, ast.Call) and _call_name(value) in _LOCK_FACTORIES:
                        self.lock_names.add(t.id)
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._cls.append(node.name)
        if any(ast.unparse(b).rsplit(".", 1)[-1] == "Thread" for b in node.bases):
            for m in node.body:
                if isinstance(m, _FUNCS) and m.name == "run":
                    self.thread_classes[node.name] = m
        for m in node.body:
            if isinstance(m, _FUNCS):
                self.funcs[f"{node.name}.{m.name}"] = m
                self.class_of[f"{node.name}.{m.name}"] = node.name
        self.generic_visit(node)
        self._cls.pop()

    def _visit_func(self, node: ast.AST) -> None:
        if not self._cls:
            self.funcs[getattr(node, "name", "")] = node
        saved, self._loop = self._loop, 0
        self.generic_visit(node)
        self._loop = saved

    visit_FunctionDef = visit_AsyncFunctionDef = _visit_func

    def _in_loop(self, node: ast.AST) -> None:
        self._loop += 1
        self.generic_visit(node)
        self._loop -= 1

    visit_For = visit_While = visit_AsyncFor = _in_loop
    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = _in_loop

    def visit_Assign(self, node: ast.Assign) -> None:
        if isinstance(node.value, ast.Call) and _call_name(node.value) in _LOCK_FACTORIES:
            for t in node.targets:
                self.lock_names.add(ast.unparse(t))
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        name, cls = _call_name(node), (self._cls[-1] if self._cls else None)
        target: ast.expr | None = None
        multiple = self._loop > 0
        if name == "Thread":
            target = next((k.value for k in node.keywords if k.arg == "target"), None)
            if target is None and len(node.args) >= 2:
                target = node.args[1]
        elif name in _SPAWN_ATTRS and node.args:
            target = node.args[0]
        elif name in _MAP_ATTRS and node.args and _POOL_NAME.search(_receiver(node)):
            target, multiple = node.args[0], True
        elif name == "run_in_executor" and len(node.args) >= 2:
            target = node.args[1]
        elif name == "to_thread" and node.args:
            target = node.args[0]
        if target is not None:
            self.spawns.append(_Spawn(target, cls, multiple))
        self.generic_visit(node)


def _resolve(target: ast.expr, cls: str | None, funcs: dict[str, ast.AST]) -> str | None:
    if isinstance(target, ast.Name):
        return target.id if target.id in funcs else None
    if (
        isinstance(target, ast.Attribute)
        and isinstance(target.value, ast.Name)
        and target.value.id == "self"
        and cls
    ):
        key = f"{cls}.{target.attr}"
        return key if key in funcs else None
    return None


def _rmw_target(node: ast.stmt) -> tuple[str, str, bool] | None:
    """(state text, base name, is subscript) when the statement reads and writes the same state."""
    if isinstance(node, ast.AugAssign):
        tgt = node.target
    elif isinstance(node, ast.Assign) and len(node.targets) == 1:
        tgt = node.targets[0]
        key = ast.unparse(tgt)
        if key not in ast.unparse(node.value) and not (
            isinstance(tgt, ast.Subscript) and ast.unparse(tgt.value) in ast.unparse(node.value)
        ):
            return None
        if isinstance(tgt, ast.Subscript) and ast.unparse(tgt.value) not in ast.unparse(node.value):
            return None
    else:
        return None
    base = tgt.value if isinstance(tgt, ast.Subscript) else tgt
    sub = isinstance(tgt, ast.Subscript)
    if isinstance(base, ast.Name):
        return ast.unparse(base), base.id, sub
    if (
        isinstance(base, ast.Attribute)
        and isinstance(base.value, ast.Name)
        and base.value.id == "self"
    ):
        return ast.unparse(base), "self", sub
    return None


class _Walk:
    """Statements of one function, with whether a lock is held at each."""

    def __init__(self, fn: ast.AST, lock_names: set[str]) -> None:
        self.fn, self.lock_names = fn, lock_names
        self.declared: set[str] = set()
        self.rmw: list[tuple[str, str, int, bool, bool]] = []  # text, base, line, held, subscript
        self.locals_: set[str] = set()
        self.calls: list[tuple[str, bool]] = []  # (callee key text, held)
        body = getattr(fn, "body", [])
        self.acquires = any(
            isinstance(n, ast.Call) and _call_name(n) == "acquire" for n in ast.walk(fn)
        )
        for n in ast.walk(fn):
            if isinstance(n, ast.Global):
                self.declared.update(n.names)
            elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                self.locals_.add(n.id)
        self.locals_ -= self.declared
        self._block(body, self.acquires)

    def _block(self, stmts: list[ast.stmt], held: bool) -> None:
        for s in stmts:
            if isinstance(s, (*_FUNCS, ast.ClassDef)):
                continue
            if isinstance(s, (ast.With, ast.AsyncWith)):
                inner = held or any(_is_lock_expr(i.context_expr, self.lock_names) for i in s.items)
                self._block(s.body, inner)
                continue
            r = _rmw_target(s)
            if r:
                self.rmw.append((r[0], r[1], s.lineno, held, r[2]))
            for n in ast.walk(s):
                if isinstance(n, ast.Call):
                    self.calls.append((ast.unparse(n.func), held))
            for field_ in ("body", "orelse", "finalbody"):
                sub = getattr(s, field_, None)
                if isinstance(sub, list) and not isinstance(s, (ast.With, ast.AsyncWith)):
                    self._block(sub, held)
            for h in getattr(s, "handlers", []):
                self._block(h.body, held)


def analyze_source(text: str) -> list[SharedStateIssue]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    c = _Collector()
    c.visit(tree)
    for cname, run in c.thread_classes.items():
        c.spawns.append(_Spawn(ast.Name(id=f"{cname}.run"), None, True))
        c.funcs.setdefault(f"{cname}.run", run)
    walks = {k: _Walk(fn, c.lock_names) for k, fn in c.funcs.items()}

    counts: dict[str, int] = {}
    resolved: list[tuple[str, _Spawn]] = []
    for sp in c.spawns:
        key = (
            sp.target.id
            if isinstance(sp.target, ast.Name) and "." in sp.target.id
            else _resolve(sp.target, sp.cls, c.funcs)
        )
        if key:
            resolved.append((key, sp))
            counts[key] = counts.get(key, 0) + 1

    def reach(root: str) -> dict[str, bool]:
        """function key -> True when every path to it from root holds a lock."""
        out: dict[str, bool] = {}
        stack = [(root, False, 0)]
        while stack:
            key, held, depth = stack.pop()
            if (key in out and not (out[key] and not held)) or depth > 4:
                continue
            out[key] = held if key not in out else (out[key] and held)
            cls = c.class_of.get(key)
            for callee, call_held in walks[key].calls:
                nxt = None
                if callee in c.funcs and not callee.startswith("self."):
                    nxt = callee
                elif callee.startswith("self.") and cls and f"{cls}.{callee[5:]}" in c.funcs:
                    nxt = f"{cls}.{callee[5:]}"
                if nxt:
                    stack.append((nxt, held or call_held, depth + 1))
        return out

    on_thread: dict[str, dict[str, bool]] = {k: reach(k) for k, _ in resolved}
    thread_fns = {f for r in on_thread.values() for f in r}
    issues: list[SharedStateIssue] = []
    seen: set[tuple[str, int]] = set()
    for key, sp in resolved:
        multiple = sp.multiple or counts[key] > 1
        for fn, caller_held in on_thread[key].items():
            w = walks[fn]
            cls = c.class_of.get(fn)
            for text_, base, line, held, sub in w.rmw:
                if held or caller_held or (text_, line) in seen:
                    continue
                if base == "self":
                    if not cls or _field_locked(text_, cls, walks, c):
                        continue
                    kind, name = "field", text_
                elif (
                    base in c.globals_
                    and base not in c.lock_names
                    and (base in w.declared or (sub and base not in w.locals_))
                ):
                    kind, name = "global", base
                else:
                    continue
                others = _other_writers(text_, base, fn, thread_fns, walks, c)
                if not (multiple or others):
                    continue
                if multiple:
                    how = "in a loop" if sp.multiple else "more than once"
                    why = f"runs on several threads at once (started {how})"
                else:
                    why = "runs on a thread and is also written elsewhere without a lock"
                seen.add((text_, line))
                issues.append(SharedStateIssue(kind, name, line, fn.split(".")[-1], why))
    return sorted(issues, key=lambda i: i.line)


def _field_locked(text_: str, cls: str, walks: dict[str, _Walk], c: _Collector) -> bool:
    """True when this field is updated under a lock somewhere: lockdiscipline's case."""
    return any(
        held for k, w in walks.items() if c.class_of.get(k) == cls
        for t, _, _, held, _s in w.rmw if t == text_
    )  # fmt: skip


def _other_writers(
    text_: str, base: str, fn: str, thread_fns: set[str], walks: dict[str, _Walk], c: _Collector
) -> bool:
    cls = c.class_of.get(fn)
    for k, w in walks.items():
        if k in thread_fns or k.endswith("__init__"):
            continue
        if base == "self" and c.class_of.get(k) != cls:
            continue
        if any(t == text_ for t, *_ in w.rmw):
            return True
    return False
