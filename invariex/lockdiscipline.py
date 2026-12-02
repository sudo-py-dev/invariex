"""Lock-discipline inference (RacerD style) for Python, from the AST.

For each class: find its lock attributes, then every ``self.<field>`` access in each method
and whether a lock was held at that point (``with self.<lock>:`` or between
``self.<lock>.acquire()`` and ``.release()`` in the same block). A field that is accessed
under a lock in one place and with no lock in another, and that is written outside
``__init__``, is an inconsistently guarded field: the likeliest place for a data race, so
``find_targets`` ranks the file above files that merely use locks.

Limits, stated so a hit is read as a lead: it is intra-class and flow-insensitive across
branches; a helper that is only ever called with the lock held shows up as unguarded
unless it is named ``*_locked``; locks held by a caller, a decorator, or another object
are invisible; aliasing (``lk = self._lock``) is not followed.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field

LOCK_FACTORIES = {
    "Lock", "RLock", "Condition", "Semaphore", "BoundedSemaphore", "Event",
}  # fmt: skip
_INIT = {"__init__", "__new__", "__del__", "__post_init__"}


@dataclass
class Access:
    field: str
    line: int
    write: bool
    locks: frozenset[str]


@dataclass
class FieldReport:
    cls: str
    field: str
    lock: str  # a lock that guards it somewhere
    guarded_line: int
    unguarded: list[Access] = field(default_factory=list)

    def text(self) -> str:
        n = self.unguarded[0]
        kind = "written" if n.write else "read"
        return (
            f"{self.cls}.{self.field} is guarded by self.{self.lock} (line {self.guarded_line}) "
            f"but {kind} without it here"
        )


def _self_attr(node: ast.AST) -> str | None:
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    ):
        return node.attr
    return None


def _is_lock_factory(value: ast.AST) -> bool:
    if isinstance(value, ast.Call):
        f = value.func
        name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
        return name in LOCK_FACTORIES - {"Event"}
    return False


class _Walker(ast.NodeVisitor):
    def __init__(self, locks: set[str]) -> None:
        self.locks = locks
        self.held: list[str] = []
        self.accesses: list[Access] = []

    def _record(self, node: ast.Attribute, write: bool) -> None:
        name = node.attr
        if name not in self.locks:
            self.accesses.append(Access(name, node.lineno, write, frozenset(self.held)))

    def visit_With(self, node: ast.With) -> None:
        taken = []
        for item in node.items:
            lk = _self_attr(item.context_expr)
            if lk is None and isinstance(item.context_expr, ast.Call):
                lk = _self_attr(item.context_expr.func)  # with self._lock():  (rare)
            if lk:
                self.locks.add(lk)
                taken.append(lk)
            self.visit(item.context_expr)
        self.held.extend(taken)
        for stmt in node.body:
            self.visit(stmt)
        for _ in taken:
            self.held.pop()

    visit_AsyncWith = visit_With  # type: ignore[assignment]

    def _block(self, stmts: list[ast.stmt]) -> None:
        added: list[str] = []
        for s in stmts:
            call = s.value if isinstance(s, ast.Expr) else None
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute):
                lk = _self_attr(call.func.value)
                if lk and call.func.attr == "acquire":
                    self.locks.add(lk)
                    self.held.append(lk)
                    added.append(lk)
                    continue
                if lk and call.func.attr == "release" and lk in added:
                    self.held.remove(lk)
                    added.remove(lk)
                    continue
            self.visit(s)
        for lk in added:
            self.held.remove(lk)

    def generic_visit(self, node: ast.AST) -> None:
        for name in ("body", "orelse", "finalbody"):
            stmts = getattr(node, name, None)
            if isinstance(stmts, list) and stmts and isinstance(stmts[0], ast.stmt):
                self._block(stmts)
        for name, value in ast.iter_fields(node):
            if name in ("body", "orelse", "finalbody") and isinstance(value, list):
                if value and isinstance(value[0], ast.stmt):
                    continue
            if isinstance(value, list):
                for v in value:
                    if isinstance(v, ast.AST):
                        self.visit(v)
            elif isinstance(value, ast.AST):
                self.visit(value)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if _self_attr(node):
            self._record(node, isinstance(node.ctx, (ast.Store, ast.Del)))
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if _self_attr(node.target):
            self._record(node.target, True)  # type: ignore[arg-type]
            self._record(node.target, False)  # type: ignore[arg-type]
        self.visit(node.value)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        return  # nested functions run later, outside the lock we are tracking

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]
    visit_Lambda = visit_FunctionDef  # type: ignore[assignment]


def analyze_source(text: str) -> list[FieldReport]:
    """Inconsistently guarded fields in ``text`` (Python source); [] on a syntax error."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    out: list[FieldReport] = []
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        out.extend(_analyze_class(cls))
    return out


def _analyze_class(cls: ast.ClassDef) -> list[FieldReport]:
    methods = [n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    method_names = {m.name for m in methods}
    locks: set[str] = set()
    for node in ast.walk(cls):
        if isinstance(node, ast.Assign) and _is_lock_factory(node.value):
            for t in node.targets:
                if (a := _self_attr(t)) or isinstance(t, ast.Name):
                    locks.add(a or t.id)  # type: ignore[union-attr]
    accesses: list[Access] = []
    written_outside_init: set[str] = set()
    for m in methods:
        walker = _Walker(locks)
        walker._block(m.body)
        accs = [a for a in walker.accesses if a.field not in method_names]
        if m.name in _INIT:
            continue
        if m.name.endswith("_locked"):
            accs = [Access(a.field, a.line, a.write, frozenset({"<caller>"})) for a in accs]
        accesses.extend(accs)
        written_outside_init |= {a.field for a in accs if a.write}
    by_field: dict[str, list[Access]] = {}
    for a in accesses:
        by_field.setdefault(a.field, []).append(a)
    reports = []
    for name, accs in sorted(by_field.items()):
        if name in locks or name not in written_outside_init:
            continue
        guarded = [a for a in accs if a.locks and a.locks != {"<caller>"}]
        bare = [a for a in accs if not a.locks]
        if guarded and bare:
            lock = sorted(next(iter(guarded)).locks)[0]
            reports.append(FieldReport(cls.name, name, lock, guarded[0].line, bare))
    return reports
