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
are invisible. Simple same-method aliases (``lk = self._lock``) are followed, subscript
writes and mutating calls (``self._items[k] = v``, ``self._items.pop(0)``) count as
writes, and accesses guarded by different locks with no lock in common are reported.
A bare read of a field that is never re-bound (only mutated in place) is not reported:
the reference itself never changes, so the read races on nothing.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

LOCK_FACTORIES = {
    "Lock", "RLock", "Condition", "Semaphore", "BoundedSemaphore", "Event",
}  # fmt: skip
_INIT = {"__init__", "__new__", "__del__", "__post_init__"}

# A `with self.<attr>:` block only implies mutual exclusion when the attribute looks
# like a lock: assigned from a lock factory, passed in under a lock-like name, or
# used with acquire()/release(). Other context managers (a time freezer, a transaction)
# must not mark accesses as guarded.
_LOCK_NAME = re.compile(r"lock|mutex|monitor", re.IGNORECASE)
# A counting semaphore admits several holders at once, so it excludes nothing; only a
# binary one (Semaphore(1), or no argument) acts as a lock.
_SEMAPHORES = {"Semaphore", "BoundedSemaphore"}


@dataclass
class Access:
    field: str
    line: int
    write: bool
    locks: frozenset[str]
    # True when the write re-binds the attribute itself (self.x = ..., +=, del self.x);
    # False for in-place mutation (self.x[k] = v, self.x.append(v)). A bare READ of a
    # field that is never re-bound races on nothing: the reference never changes.
    rebind: bool = False
    # True for a read inside a branch condition (if/while/ternary test): the check of a
    # check-then-act. A bare read anywhere else is one atomic attribute load in Python.
    in_test: bool = False


@dataclass
class FieldReport:
    cls: str
    field: str
    lock: str  # a lock that guards it somewhere
    guarded_line: int
    unguarded: list[Access] = field(default_factory=list)
    # When set, the field is guarded by self.<lock> at guarded_line but by a
    # DIFFERENT lock at this (lock, line): two locks do not exclude each other.
    different: tuple[str, int] | None = None

    def text(self) -> str:
        if self.different:
            other_lock, other_line = self.different
            return (
                f"{self.cls}.{self.field} is guarded by self.{self.lock} "
                f"(line {self.guarded_line}) but by self.{other_lock} (line {other_line}); "
                "different locks do not exclude each other"
            )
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
        if name in _SEMAPHORES:
            arg = value.args[0] if value.args else None
            if arg is None:
                arg = next((k.value for k in value.keywords if k.arg == "value"), None)
            return arg is None or (isinstance(arg, ast.Constant) and arg.value == 1)
        return name in LOCK_FACTORIES - {"Event"}
    return False


def _body_awaits(body: list[ast.stmt]) -> bool:
    """Whether a block suspends (await / async for / async with), nested defs excluded."""
    stack: list[ast.AST] = list(body)
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.Await, ast.AsyncFor, ast.AsyncWith)):
            return True
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        stack.extend(ast.iter_child_nodes(n))
    return False


def _is_counting_semaphore(value: ast.AST) -> bool:
    if not isinstance(value, ast.Call):
        return False
    f = value.func
    name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
    return name in _SEMAPHORES and not _is_lock_factory(value)


# Method names that mutate the collection they are called on. `self._items.pop(0)`
# is a write to `_items`, the same as `self._items[k] = v`; reads use other names.
_MUTATING = {
    "add",
    "append",
    "clear",
    "discard",
    "extend",
    "insert",
    "pop",
    "popitem",
    "remove",
    "reverse",
    "setdefault",
    "sort",
    "update",
}


class _Walker(ast.NodeVisitor):
    def __init__(
        self,
        locks: set[str],
        aliases: dict[str, str] | None = None,
        not_locks: set[str] | None = None,
        methods: set[str] | None = None,
    ) -> None:
        self.locks = locks
        self.not_locks = not_locks or set()
        self.aliases = aliases or {}
        self.methods = methods or set()
        self.held: list[str] = []
        self.accesses: list[Access] = []
        self.test_depth = 0  # >0 while inside an if/while/ternary condition
        # self.<method>(...) call sites: (method, locks held there)
        self.calls: list[tuple[str, frozenset[str]]] = []
        # Locks taken with `async with` -> whether any such region awaits inside, and
        # locks taken with a plain `with` (thread locks).
        self.async_locks: dict[str, bool] = {}
        self.sync_locks: set[str] = set()

    def _record(self, node: ast.Attribute, write: bool, rebind: bool = False) -> None:
        name = node.attr
        if name not in self.locks:
            self.accesses.append(
                Access(
                    name,
                    node.lineno,
                    write,
                    frozenset(self.held),
                    rebind and write,
                    in_test=self.test_depth > 0,
                )
            )

    def _resolve_lock(self, node: ast.AST) -> str | None:
        lk = _self_attr(node)
        if lk is None and isinstance(node, ast.Name):
            lk = self.aliases.get(node.id)  # lk = self._lock, then `with lk:`
        return lk

    def visit_With(self, node: ast.With) -> None:
        taken = []
        for item in node.items:
            lk = self._resolve_lock(item.context_expr)
            from_call = False
            if lk is None and isinstance(item.context_expr, ast.Call):
                # with self._locked():  a lock-returning helper. Any other called context
                # manager (an error catcher, a reconnect guard, a transaction) is not a lock.
                lk = _self_attr(item.context_expr.func)
                from_call = lk is not None and bool(_LOCK_NAME.search(lk))
                if not from_call:
                    lk = None
            if (
                lk
                and lk not in self.not_locks
                and (from_call or lk in self.locks or _LOCK_NAME.search(lk))
            ):
                self.locks.add(lk)
                taken.append(lk)
            self.visit(item.context_expr)
        if isinstance(node, ast.AsyncWith):
            yields = _body_awaits(node.body)
            for lk in taken:
                self.async_locks[lk] = self.async_locks.get(lk, False) or yields
        else:
            self.sync_locks.update(taken)
        self.held.extend(taken)
        for stmt in node.body:
            self.visit(stmt)
        for _ in taken:
            self.held.pop()

    visit_AsyncWith = visit_With  # type: ignore[assignment]

    def _visit_test(self, test: ast.AST) -> None:
        self.test_depth += 1
        try:
            self.visit(test)
        finally:
            self.test_depth -= 1

    def visit_If(self, node: ast.If) -> None:
        self._visit_test(node.test)
        self._block(node.body)
        self._block(node.orelse)

    def visit_While(self, node: ast.While) -> None:
        self._visit_test(node.test)
        self._block(node.body)
        self._block(node.orelse)

    def visit_IfExp(self, node: ast.IfExp) -> None:
        self._visit_test(node.test)
        self.visit(node.body)
        self.visit(node.orelse)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        # self._sessions[sid] = s and del self._sessions[sid] are in-place writes
        # to _sessions; they mutate but never re-bind the reference.
        if _self_attr(node.value) is not None:
            self._record(node.value, isinstance(node.ctx, (ast.Store, ast.Del)))  # type: ignore[arg-type]
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        m = _self_attr(node.func)
        if m is not None and m in self.methods:
            self.calls.append((m, frozenset(self.held)))
        # self._items.append(x) and friends are writes to _items.
        if isinstance(node.func, ast.Attribute):
            base = _self_attr(node.func.value)
            if base is not None and node.func.attr in _MUTATING:
                self._record(node.func.value, True)  # type: ignore[arg-type]
        self.generic_visit(node)

    def _block(self, stmts: list[ast.stmt]) -> None:
        added: list[str] = []
        for s in stmts:
            call = s.value if isinstance(s, ast.Expr) else None
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute):
                lk = self._resolve_lock(call.func.value)
                if lk in self.not_locks:
                    lk = None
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
            rebind = isinstance(node.ctx, (ast.Store, ast.Del))
            self._record(node, rebind, rebind)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if _self_attr(node.target):
            self._record(node.target, True, True)  # type: ignore[arg-type]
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
    not_locks: set[str] = set()
    for node in ast.walk(cls):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                name = _self_attr(t) or (t.id if isinstance(t, ast.Name) else None)
                if name is None:
                    continue
                if _is_lock_factory(node.value):
                    locks.add(name)
                elif _is_counting_semaphore(node.value):
                    not_locks.add(name)
    locks -= not_locks

    def walk(m: ast.FunctionDef | ast.AsyncFunctionDef) -> _Walker:
        # Simple same-method aliases: lk = self._lock, then `with lk:` or lk.acquire().
        # The aliased attribute need not be a known lock: locks assigned through
        # properties or __init__ of another class are invisible to the factory scan,
        # and a name used as `with name:` is treated as a lock either way.
        aliases: dict[str, str] = {}
        for node in ast.walk(m):
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            ):
                attr = _self_attr(node.value)
                if attr is not None and attr not in method_names:
                    aliases[node.targets[0].id] = attr
        w = _Walker(locks, aliases, not_locks, method_names)
        w._block(m.body)
        return w

    walkers = {m.name: walk(m) for m in methods}
    # Locks a private helper inherits from its callers: held at EVERY call site in the
    # class (RacerD-style, one class deep). A helper with no in-class caller, or a public
    # one (callable from outside without the lock), inherits nothing.
    inherited: dict[str, frozenset[str]] = {}
    for _ in range(3):  # helpers calling helpers: a short fixpoint
        sites: dict[str, list[frozenset[str]]] = {}
        for caller, w in walkers.items():
            extra = inherited.get(caller, frozenset())
            for callee, held in w.calls:
                if callee != caller:
                    sites.setdefault(callee, []).append(held | extra)
        new: dict[str, frozenset[str]] = {}
        for callee, helds in sites.items():
            if callee.startswith("_") and not callee.startswith("__") and helds:
                common = frozenset.intersection(*helds)
                if common:
                    new[callee] = common
        if new == inherited:
            break
        inherited = new

    async_yield: dict[str, bool] = {}
    thread_locks: set[str] = set()
    for w in walkers.values():
        thread_locks |= w.sync_locks
        for lk, y in w.async_locks.items():
            async_yield[lk] = async_yield.get(lk, False) or y
    # An asyncio lock whose regions never await excludes nothing that the event loop does
    # not already exclude: code between two awaits runs atomically. Accesses under it are
    # no safer than bare ones, and bare ones race only across an await (asynccheck's job).
    inert = {lk for lk, y in async_yield.items() if not y and lk not in thread_locks}

    accesses: list[Access] = []
    written_outside_init: set[str] = set()
    for m in methods:
        accs = [a for a in walkers[m.name].accesses if a.field not in method_names]
        if m.name in _INIT:
            continue
        if m.name.endswith("_locked"):
            accs = [
                Access(a.field, a.line, a.write, frozenset({"<caller>"}), a.rebind, a.in_test)
                for a in accs
            ]
        elif m.name in inherited:
            extra = inherited[m.name]
            accs = [
                Access(a.field, a.line, a.write, a.locks | extra, a.rebind, a.in_test) for a in accs
            ]
        accesses.extend(accs)
        written_outside_init |= {a.field for a in accs if a.write}
    rebound_outside_init = {a.field for a in accesses if a.write and a.rebind}
    by_field: dict[str, list[Access]] = {}
    for a in accesses:
        by_field.setdefault(a.field, []).append(a)
    reports = []
    for name, accs in sorted(by_field.items()):
        if name in locks or name not in written_outside_init:
            continue
        guarded = [a for a in accs if a.locks and a.locks != {"<caller>"}]
        if guarded and all(a.locks <= inert for a in guarded):
            continue
        bare = [a for a in accs if not a.locks]
        if name not in rebound_outside_init:
            # The reference never changes, so a bare read races on nothing. Only a
            # bare in-place write (self.x[k] = v, self.x.pop()) is worth reporting.
            bare = [a for a in bare if a.write]
        else:
            # A bare read is one atomic load; it matters when it decides a branch (the
            # check of a check-then-act). Other bare reads are dropped as noise.
            bare = [a for a in bare if a.write or a.in_test]
        if guarded and bare:
            lock = sorted(next(iter(guarded)).locks)[0]
            reports.append(FieldReport(cls.name, name, lock, guarded[0].line, bare))
        elif guarded:
            common = set.intersection(*(set(a.locks) for a in guarded))
            if not common:
                first = guarded[0]
                other = next(a for a in guarded if a.locks != first.locks)
                reports.append(
                    FieldReport(
                        cls.name,
                        name,
                        sorted(first.locks)[0],
                        first.line,
                        [],
                        different=(sorted(other.locks)[0], other.line),
                    )
                )
    return reports
