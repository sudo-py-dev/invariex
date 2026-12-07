"""Check-then-act on shared containers, direct or through helpers (Python, from the AST).

    cache = {}
    def get(k):
        if k not in cache:          # two threads can both pass this test
            cache[k] = load(k)      # and both load, or one overwrites the other
        return cache[k]

    def has(k): return k in cache   # helpers: each call may lock inside, but the pair is
    def drop(k): del cache[k]       # still not atomic
    def evict(k):
        if has(k):
            drop(k)                 # KeyError, or drops what another thread just stored

Also the limit form: `if len(items) >= MAX: raise` followed by `items[k] = v` lets two threads
both pass the limit.

Reported only in a file that uses threads, for a container the file creates (a module
global, a class attribute or a `self.` attribute assigned a dict, set, list or deque), when
the test and the change are not under one lock. Test forms: `k in D`, `k not in D`,
`D.get(k) is None`, `not D.get(k)`, `len(D) < n`, and a same-file helper that does one of
these. Change forms: `D[k] = v`, `del D[k]`, `D.pop(k)`, `add`, `append`, `remove`, `update`
and a same-file helper that does one. `setdefault` is atomic and is not a change.

A lock taken by a caller in another file is invisible, and neither is a container that only
one thread ever touches, so this is a lead to confirm, not a proof. Async functions are left
to the async check. Helpers are matched by bare name, and a name defined twice is
skipped. A function that calls anything named like `acquire` is treated as guarded and
skipped.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass

from .lazyinit import _FUNCS, _is_lock, _lock_names, _uses_threads

_CONTAINER_CALLS = {"dict", "set", "list", "deque", "defaultdict", "OrderedDict", "Counter"}
_MUTATORS = {"add", "append", "appendleft", "remove", "discard", "update", "extend", "insert",
             "popitem", "clear", "pop"}  # fmt: skip
_EXITS = (ast.Return, ast.Raise, ast.Continue, ast.Break)
_DISPLAYS = (ast.Dict, ast.Set, ast.List, ast.DictComp, ast.SetComp, ast.ListComp)


@dataclass
class CheckAct:
    state: str
    line: int
    function: str
    via: str = ""

    def text(self) -> str:
        how = f" (through {self.via}())" if self.via else ""
        return (
            f"{self.state} is tested and then changed in {self.function}() at line "
            f"{self.line}{how} with no lock around both: two threads can pass the test "
            "together"
        )


def _is_container_value(v: ast.expr | None) -> bool:
    if isinstance(v, _DISPLAYS):
        return True
    if isinstance(v, ast.Call):
        f = v.func
        return (
            f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
        ) in _CONTAINER_CALLS
    return False


def _containers(tree: ast.AST) -> set[str]:
    """Names the file assigns a container to: `D` (module or class level), `self.D`, `Cls.D`.

    A plain name assigned inside a function is a local and is not shared state.
    """
    out: set[str] = set()

    def visit(node: ast.AST, in_func: bool, cls: str = "") -> None:
        for n in ast.iter_child_nodes(node):
            inner = in_func or isinstance(n, _FUNCS)
            targets: list[ast.expr] = []
            value = None
            if isinstance(n, ast.Assign):
                targets, value = list(n.targets), n.value
            elif isinstance(n, ast.AnnAssign) and n.value is not None:
                targets, value = [n.target], n.value
            if _is_container_value(value):
                for t in targets:
                    if isinstance(t, ast.Attribute) or (isinstance(t, ast.Name) and not in_func):
                        out.add(_norm(ast.unparse(t)))
                    if cls and isinstance(t, ast.Name) and not in_func:  # class attribute
                        out.update({f"self.{t.id}", f"{cls}.{t.id}"})
            visit(n, inner, n.name if isinstance(n, ast.ClassDef) else (cls if inner else ""))

    visit(tree, False)
    return out


def _norm(text: str) -> str:
    """`cls.x` and `self.x` are the same state; `Foo.x` stays."""
    return "self." + text[4:] if text.startswith("cls.") else text


def _state_of(expr: ast.expr, known: set[str]) -> str | None:
    text = _norm(ast.unparse(expr))
    return text if text in known else None


def _tests(test: ast.expr, known: set[str]) -> list[tuple[str, str | None]]:
    """(state, helper) pairs: what a condition tests. `helper` is a called name or None."""
    out: list[tuple[str, str | None]] = []
    for n in ast.walk(test):
        if isinstance(n, ast.Compare) and len(n.ops) == 1:
            op, right = n.ops[0], n.comparators[0]
            if isinstance(op, (ast.In, ast.NotIn)) and (s := _state_of(right, known)):
                out.append((s, None))
            elif isinstance(op, (ast.Is, ast.IsNot, ast.Eq, ast.NotEq)):
                left = n.left
                if (
                    isinstance(left, ast.Call)
                    and isinstance(left.func, ast.Attribute)
                    and left.func.attr == "get"
                    and (s := _state_of(left.func.value, known))
                    and isinstance(right, ast.Constant)
                    and right.value is None
                ):
                    out.append((s, None))
            elif isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)):
                for side in (n.left, right):
                    if (
                        isinstance(side, ast.Call)
                        and getattr(side.func, "id", "") == "len"
                        and side.args
                        and (s := _state_of(side.args[0], known))
                    ):
                        out.append((s, None))
        elif (
            isinstance(n, ast.UnaryOp)
            and isinstance(n.op, ast.Not)
            and isinstance(n.operand, ast.Call)
            and isinstance(n.operand.func, ast.Attribute)
            and n.operand.func.attr == "get"
            and (s := _state_of(n.operand.func.value, known))
        ):
            out.append((s, None))
        elif isinstance(n, ast.Call):
            name = _callee(n)
            if name:
                out.append(("", name))
    return out


def _callee(call: ast.Call) -> str | None:
    f = call.func
    if isinstance(f, ast.Name):
        return f.id
    if (
        isinstance(f, ast.Attribute)
        and isinstance(f.value, ast.Name)
        and f.value.id in ("self", "cls")
    ):
        return f.attr
    return None


def _mutated(node: ast.AST, known: set[str]) -> set[str]:
    """States changed anywhere under `node`, ignoring lock structure."""
    out: set[str] = set()
    for n in ast.walk(node):
        tgts: list[ast.expr] = []
        if isinstance(n, ast.Assign):
            tgts = list(n.targets)
        elif isinstance(n, (ast.AugAssign, ast.AnnAssign)):
            tgts = [n.target]
        elif isinstance(n, ast.Delete):
            tgts = list(n.targets)
        for t in tgts:
            if isinstance(t, ast.Subscript) and (s := _state_of(t.value, known)):
                out.add(s)
        if (
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr in _MUTATORS
            and (s := _state_of(n.func.value, known))
        ):
            if n.func.attr == "pop" and len(n.args) > 1:
                continue  # pop(k, default) cannot fail and is not a check-then-act step
            out.add(s)
    return out


def _helper_summaries(
    tree: ast.AST, known: set[str]
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """name -> states it tests / states it changes, for same-file functions defined once."""
    defs: dict[str, list[ast.AST]] = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.FunctionDef):
            defs.setdefault(n.name, []).append(n)
    tests: dict[str, set[str]] = {}
    writes: dict[str, set[str]] = {}
    for name, fns in defs.items():
        if len(fns) != 1:
            continue
        fn = fns[0]
        t: set[str] = set()
        for n in ast.walk(fn):
            if isinstance(n, ast.Compare):
                t.update(s for s, h in _tests(n, known) if not h and s)
            elif (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr == "get"
            ):
                if s := _state_of(n.func.value, known):
                    t.add(s)
        tests[name] = t
        writes[name] = _mutated(fn, known)
    return tests, writes


def _unguarded_changes(
    body: list[ast.stmt], known: set[str], locks: frozenset[str], held: bool = False
) -> list[tuple[int, set[str], str]]:
    """(line, states, helper) of statements that change state outside any lock."""
    out: list[tuple[int, set[str], str]] = []
    for s in body:
        if isinstance(s, (*_FUNCS, ast.ClassDef)):
            continue
        if isinstance(s, (ast.With, ast.AsyncWith)):
            inner = held or any(_is_lock(i.context_expr, locks) for i in s.items)
            out += _unguarded_changes(s.body, known, locks, inner)
            continue
        simple = not any(
            isinstance(getattr(s, f, None), list) for f in ("body", "orelse", "finalbody")
        )
        if simple and not held:
            states = _mutated(s, known)
            if states:
                out.append((s.lineno, states, ""))
            else:
                for n in ast.walk(s):
                    if isinstance(n, ast.Call) and (c := _callee(n)):
                        out.append((s.lineno, set(), c))
        else:
            for f in ("body", "orelse", "finalbody"):
                sub = getattr(s, f, None)
                if isinstance(sub, list):
                    out += _unguarded_changes(sub, known, locks, held)
            for h in getattr(s, "handlers", []):
                out += _unguarded_changes(h.body, known, locks, held)
    return out


def _takes_lock_by_call(fn: ast.FunctionDef) -> bool:
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            if "acquire" in name.lower():
                return True
    return False


def analyze_source(text: str) -> list[CheckAct]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    if not _uses_threads(tree):
        return []
    known = _containers(tree)
    if not known:
        return []
    locks = frozenset(_lock_names(tree))
    h_tests, h_writes = _helper_summaries(tree, known)
    found: list[CheckAct] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef) or fn.name == "__init__":
            continue
        if _takes_lock_by_call(fn):
            continue  # `_acquireLock()` / `lock.acquire()` ... `finally: release()`: guarded
        stack: list[tuple[list[ast.stmt], bool]] = [(fn.body, False)]
        while stack:
            body, held = stack.pop()
            for idx, s in enumerate(body):
                if isinstance(s, (*_FUNCS, ast.ClassDef)):
                    continue
                if isinstance(s, (ast.With, ast.AsyncWith)):
                    inner = held or any(_is_lock(i.context_expr, locks) for i in s.items)
                    stack.append((s.body, inner))
                    continue
                if isinstance(s, ast.If) and not held:
                    tested: dict[str, str] = {}
                    for state, helper in _tests(s.test, known):
                        if state:
                            tested[state] = ""
                        elif helper in h_tests:
                            for st in h_tests[helper]:
                                tested.setdefault(st, helper)
                    if tested:
                        after: list[ast.stmt] = []
                        if s.body and isinstance(s.body[-1], _EXITS):
                            # `if k in D: return D[k]` then `D[k] = v`: the act follows the test
                            after = body[idx + 1 :]
                        for line, states, helper in _unguarded_changes(
                            s.body + s.orelse + after, known, locks
                        ):
                            if helper:
                                states = h_writes.get(helper, set())
                            hit = sorted(states & tested.keys())
                            if hit:
                                via = tested[hit[0]] or (helper if helper in h_writes else "")
                                found.append(CheckAct(hit[0], line, fn.name, via))
                                break
                for f in ("body", "orelse", "finalbody"):
                    sub = getattr(s, f, None)
                    if isinstance(sub, list):
                        stack.append((sub, held))
                for h in getattr(s, "handlers", []):
                    stack.append((h.body, held))
    uniq = {(c.state, c.line): c for c in found}
    return sorted(uniq.values(), key=lambda c: c.line)
