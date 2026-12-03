"""Stale-future race: a scheduled callback acts on a stored future without a state check.

The bug shape: an object stores a future-like attribute (``self._waiter``), and a
timer-scheduled callback (registered with ``loop.call_later`` / ``loop.call_at``) tests
that attribute for presence (``if self._waiter:``) and, on that strength alone, takes a
destructive action: it cancels the attribute or calls a teardown method such as
``self.force_close()``. Between the scheduling and the firing, another callback may have
created, completed or replaced the future; without a ``.done()`` / ``.cancelled()``
state check, the timer acts on a stale reference.

aiohttp 3.10.5 is the reference: ``_process_keepalive`` ran
``if self._waiter: self.force_close()``. The keepalive timer could fire between
``data_received`` and the creation of the next waiter, closing a live connection; the
3.10.6 fix tracks request progress explicitly instead of trusting the bare presence of
the future (aio-libs/aiohttp#9140).

Detection is static and per file, AST-based:

1. collect the methods registered as timer callbacks (``call_later``/``call_at`` with a
   ``self.<method>`` argument);
2. in those methods, find a guard that tests a ``self`` attribute only for presence
   (truthiness or ``is not None``) with no ``.done()`` / ``.cancelled()`` call on it;
3. report when the guarded body cancels that attribute or calls a ``self`` teardown
   method (``force_close``, ``close``, ``abort``, ``cancel``, ``destroy``, ``reset``).

Limits, stated so a hit is read as a lead: Python only; only one level of teardown
indirection (``self.force_close()``) is followed, not deeper call chains; an attribute
that cannot change between scheduling and firing is a false lead; a guard that checks
state reads as clean, which is exactly what the regression benchmark's pass-on-fixed
leg asserts.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass

_TEARDOWN = {"force_close", "close", "abort", "cancel", "destroy", "reset", "terminate"}
_STATE_CHECK = {"done", "cancelled"}


@dataclass
class StaleFutureReport:
    attribute: str
    callback: str
    guard_line: int
    action: str

    def text(self) -> str:
        return (
            f"{self.callback} acts on self.{self.attribute} guarded only by its presence "
            f"(line {self.guard_line}): {self.action} with no .done()/.cancelled() check, "
            "so a timer firing between callbacks can act on a stale future"
        )


def _timer_callbacks(tree: ast.AST) -> set[str]:
    """Names of ``self`` methods passed to loop.call_later / call_at."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr in ("call_later", "call_at")):
            continue
        for arg in node.args[1:]:
            if (
                isinstance(arg, ast.Attribute)
                and isinstance(arg.value, ast.Name)
                and arg.value.id == "self"
            ):
                names.add(arg.attr)
    return names


def _guarded_attr(test: ast.expr) -> str | None:
    """The ``self`` attribute a guard tests for presence only, or None.

    Returns None (not a presence-only guard) when the test already includes a state
    check such as ``not self._waiter.done()``.
    """
    for node in ast.walk(test):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _STATE_CHECK
        ):
            return None
    if (
        isinstance(test, ast.Attribute)
        and isinstance(test.value, ast.Name)
        and test.value.id == "self"
    ):
        return test.attr
    if (
        isinstance(test, ast.Compare)
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.IsNot)
        and isinstance(test.left, ast.Attribute)
        and isinstance(test.left.value, ast.Name)
        and test.left.value.id == "self"
        and len(test.comparators) == 1
        and isinstance(test.comparators[0], ast.Constant)
        and test.comparators[0].value is None
    ):
        return test.left.attr
    return None


def _actions(body: list[ast.stmt], attr: str) -> str | None:
    """The destructive action taken under the guard, if any."""
    for node in ast.walk(ast.Module(body=body, type_ignores=[])):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        f = node.func
        # self._waiter.cancel() / .close()
        if (
            f.attr in _TEARDOWN
            and isinstance(f.value, ast.Attribute)
            and f.value.attr == attr
            and isinstance(f.value.value, ast.Name)
            and f.value.value.id == "self"
        ):
            return f"self.{attr}.{f.attr}()"
        # self.force_close() and friends, one level of indirection
        if f.attr in _TEARDOWN and isinstance(f.value, ast.Name) and f.value.id == "self":
            return f"self.{f.attr}()"
    return None


def analyze_source(text: str) -> list[StaleFutureReport]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    callbacks = _timer_callbacks(tree)
    if not callbacks:
        return []
    reports: list[StaleFutureReport] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name not in callbacks:
            continue
        for sub in ast.walk(node):
            if not isinstance(sub, ast.If):
                continue
            attr = _guarded_attr(sub.test)
            if attr is None:
                continue
            action = _actions(sub.body, attr)
            if action:
                reports.append(StaleFutureReport(attr, node.name, sub.lineno, action))
    return reports
