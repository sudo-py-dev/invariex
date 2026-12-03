"""Cross-file resource ownership: who disposes objects that another module still uses.

A one-directional hazard shape: file A keeps a bounded container of shared resources and
disposes them on eviction, while file B defines those resources and hands them to callers
whose use outlives A's eviction decision. urllib3 1.26.15 is the reference: poolmanager.py
built ``RecentlyUsedContainer(num_pools, dispose_func=lambda p: p.close())`` and evicted
pools whose connections requests in connectionpool.py were still using; the 1.26.16 fix
removed the disposal callback entirely. Analyzed file by file, the buggy and fixed trees
look identical to a signal ranker: the fix *removes* code.

Two cheap, deterministic passes, no LLM:

* **disposal sites** (AST, per file): a container constructed with an eviction callback
  that closes what it evicts (``dispose_func=lambda p: p.close()`` and friends), or an
  eviction loop that pops from a container and closes the popped value in the same
  function. Each site scores the owning file: eviction racing in-flight use is the hazard.
* **linking** (repo-wide, in ``find_targets``): the disposing file's imports are filtered
  by the disposal's own name hints - the container's attribute name and the callback's
  parameter, so ``self.pools`` points at ``HTTPConnectionPool`` and not at every class
  the module happens to import. The defining file of a hinted class is credited with a
  ``disposed-elsewhere`` lead: its instances are the ones evicted out from under users.

Limits, stated so a hit is read as a lead: Python only; callbacks are recognized when the
value is a lambda that calls close()/dispose()/shutdown() and friends on its parameter;
the link is a name match over import edges, not flow analysis, so whether the container
actually holds the linked class is unproven; only files that already rank for some signal
can receive cross-file credit.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field

# Constructor keywords that hand a container a callback run on each evicted value.
DISPOSE_KWARGS = {
    "dispose_func",
    "on_evict",
    "evict_callback",
    "on_remove",
    "on_delete",
    "disposer",
}
# Methods whose call on an evicted object means "torn down while others may hold it".
DISPOSE_METHODS = {"close", "dispose", "shutdown", "release", "terminate"}

EVICT_CALLBACK_SCORE = 8
DISPOSED_ELSEWHERE_SCORE = 6
DISPOSED_ELSEWHERE_CAP = 2  # linkers counted per file


@dataclass
class Disposal:
    line: int
    kind: str  # "evict-callback" or "evict-loop"
    text: str
    hints: set[str] = field(default_factory=set)  # name stems of what is disposed
    container: str = ""  # attribute/name holding the evicted entries, when known


@dataclass
class Facts:
    disposals: list[Disposal] = field(default_factory=list)
    imports: dict[str, str] = field(default_factory=dict)  # class name -> module stem
    classes: set[str] = field(default_factory=set)
    uses: dict[str, int] = field(default_factory=dict)  # class name -> load count


def _stems(*names: str) -> set[str]:
    """Lowercase name stems, singularized (``pools`` -> ``pool``); drops short ones."""
    out = set()
    for n in names:
        n = n.lower().lstrip("_")
        if n.endswith("s") and len(n) > 3:
            n = n[:-1]
        if len(n) >= 3:
            out.add(n)
    return out


def _lambda_closes_param(value: ast.expr) -> set[str]:
    """The parameter names of a lambda that disposes its own argument, else empty."""
    if not isinstance(value, ast.Lambda):
        return set()
    params = {a.arg for a in value.args.args}
    for n in ast.walk(value.body):
        if (
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr in DISPOSE_METHODS
            and isinstance(n.func.value, ast.Name)
            and n.func.value.id in params
        ):
            return params
    return set()


def _target_names(target: ast.expr) -> list[str]:
    if isinstance(target, ast.Attribute):
        return [target.attr]
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        return [n for t in target.elts for n in _target_names(t)]
    return []


def extract(text: str, rel: str = "") -> Facts:
    """Per-file lifecycle facts. Unparseable files yield empty facts."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return Facts()
    lines = text.splitlines()
    facts = Facts()
    imported_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            stem = (node.module or "").rsplit(".", 1)[-1]
            for alias in node.names:
                if node.module and alias.name[:1].isupper():
                    facts.imports[alias.asname or alias.name] = stem
                    imported_names.add(alias.asname or alias.name)
        elif isinstance(node, ast.ClassDef):
            facts.classes.add(node.name)
        elif isinstance(node, ast.Assign):
            call = node.value if isinstance(node.value, ast.Call) else None
            if not call:
                continue
            for kw in call.keywords:
                if kw.arg in DISPOSE_KWARGS and (params := _lambda_closes_param(kw.value)):
                    names = [n for t in node.targets for n in _target_names(t)]
                    facts.disposals.append(
                        Disposal(
                            node.lineno,
                            "evict-callback",
                            lines[node.lineno - 1].strip()[:160],
                            _stems(*names, *params),
                            names[0] if names else "",
                        )
                    )
                    break
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            site = _capacity_eviction(node)
            if site is not None:
                pop, close = site
                recv = pop.func.value  # type: ignore[attr-defined]
                names = recv.attr if isinstance(recv, ast.Attribute) else getattr(recv, "id", "")
                facts.disposals.append(
                    Disposal(
                        pop.lineno,
                        "evict-loop",
                        "evicts from a container and disposes the value at line "
                        f"{close.lineno}: " + lines[pop.lineno - 1].strip()[:120],
                        _stems(names),
                        names,
                    )
                )
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in imported_names:
            facts.uses[node.id] = facts.uses.get(node.id, 0) + 1
    return facts


def link(facts_by_path: dict[str, Facts]) -> dict[str, list[tuple[str, Disposal, list[str]]]]:
    """Map each disposed-elsewhere file to (disposing path, site, class names) triples.

    A file B is linked when a disposing file A imports one of B's classes from B's
    module, uses the name, and the class name matches one of the disposal's hints
    (``pool`` matches ``HTTPConnectionPool``, not ``LocationValueError``). One entry per
    (A, B) pair, listing every matched class. Same-directory module matches win over
    same-stem matches elsewhere.
    """
    links: dict[str, list[tuple[str, Disposal, list[str]]]] = {}
    for a_path, fa in facts_by_path.items():
        if not fa.disposals:
            continue
        a_dir = a_path.rsplit("/", 1)[0] if "/" in a_path else ""
        for d in fa.disposals:
            if not d.hints:
                continue
            for name, stem in fa.imports.items():
                if fa.uses.get(name, 0) < 1 or not any(h in name.lower() for h in d.hints):
                    continue
                candidates = [
                    b_path
                    for b_path, fb in facts_by_path.items()
                    if b_path != a_path
                    and name in fb.classes
                    and (b_path.endswith(stem + ".py") or f"/{stem}/" in b_path)
                ]
                candidates.sort(key=lambda b: 0 if b.rsplit("/", 1)[0] == a_dir else 1)
                if not candidates:
                    continue
                b_path = candidates[0]
                entries = links.setdefault(b_path, [])
                for prev_a, _prev_d, names in entries:
                    if prev_a == a_path:
                        if name not in names:
                            names.append(name)
                        break
                else:
                    entries.append((a_path, d, [name]))
    return links


def _container_key(node: ast.AST) -> str:
    return ast.dump(node)


def _as_pop(node: ast.AST) -> ast.Call | None:
    """``c.pop(k)`` / ``c.popitem()``, also through ``[1]`` (the value of a popped item)."""
    if isinstance(node, ast.Subscript):
        node = node.value
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("popitem", "pop")
    ):
        return node
    return None


def _capacity_eviction(fn: ast.AST) -> tuple[ast.Call, ast.Call] | None:
    """(pop, close) when ``fn`` evicts for capacity and disposes what it evicted.

    Eviction, not teardown or hand-out: the value popped from a container is the one
    closed (``c.pop(k).close()`` or ``v = c.pop(k)`` ... ``v.close()``), and the pop is
    driven by size: ``popitem(last=False)`` on an ordered/LRU container, or a ``len(c)``
    comparison in the same function. Deleting a named entry (``delete_queue``), draining
    everything on shutdown (``while d: d.popitem()[1].close()``) and taking a free
    connection off a list (``pool.pop()``) are not eviction.
    """
    calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)]
    sized: set[str] = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Compare):
            for side in (n.left, *n.comparators):
                if (
                    isinstance(side, ast.Call)
                    and isinstance(side.func, ast.Name)
                    and side.func.id == "len"
                    and side.args
                ):
                    sized.add(_container_key(side.args[0]))
    popped_names: dict[str, ast.Call] = {}
    for n in ast.walk(fn):
        if isinstance(n, ast.Assign) and (c := _as_pop(n.value)) is not None:
            for t in n.targets:
                for name in _target_names(t):
                    popped_names[name] = c
    for close in calls:
        f = close.func
        if not (isinstance(f, ast.Attribute) and f.attr in DISPOSE_METHODS):
            continue
        obj = f.value
        pop = _as_pop(obj)
        if pop is None and isinstance(obj, ast.Name) and obj.id in popped_names:
            pop = popped_names[obj.id]
        if pop is None:
            continue
        container = pop.func.value  # type: ignore[attr-defined]
        lru_pop = pop.func.attr == "popitem" and any(  # type: ignore[attr-defined]
            k.arg == "last" and isinstance(k.value, ast.Constant) and k.value.value is False
            for k in pop.keywords
        )
        if lru_pop or _container_key(container) in sized:
            return pop, close
    return None
