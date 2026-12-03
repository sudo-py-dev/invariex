"""Stale-future engine: timer callbacks acting on stored futures without a state check."""

from invariex.stalefuture import analyze_source

RACY = """
import asyncio

class Conn:
    def __init__(self, loop):
        self._waiter = None
        self._loop = loop

    def arm(self):
        self._keepalive = self._loop.call_later(5, self._process_keepalive)

    def _process_keepalive(self):
        if self._waiter:
            self.force_close()

    def force_close(self):
        self._closed = True
"""

FIXED = """
import asyncio

class Conn:
    def __init__(self, loop):
        self._waiter = None
        self._loop = loop

    def arm(self):
        self._keepalive = self._loop.call_later(5, self._process_keepalive)

    def _process_keepalive(self):
        if self._waiter is not None and not self._waiter.done():
            self.force_close()

    def force_close(self):
        self._closed = True
"""

NO_TIMER = """
class Conn:
    def close(self):
        if self._waiter:
            self._waiter.cancel()
"""

DIRECT_CANCEL = """
class Conn:
    def arm(self):
        self._loop.call_at(self._loop.time() + 5, self._on_timer)

    def _on_timer(self):
        if self._task is not None:
            self._task.cancel()
"""


def test_presence_only_guard_with_teardown_flagged():
    reps = analyze_source(RACY)
    assert len(reps) == 1
    assert reps[0].attribute == "_waiter" and reps[0].callback == "_process_keepalive"
    assert "force_close" in reps[0].action


def test_state_checked_guard_is_clean():
    assert analyze_source(FIXED) == []


def test_unscheduled_method_is_clean():
    assert analyze_source(NO_TIMER) == []


def test_direct_cancel_of_guarded_attribute_flagged():
    reps = analyze_source(DIRECT_CANCEL)
    assert len(reps) == 1 and reps[0].action == "self._task.cancel()"


def test_syntax_error_is_clean():
    assert analyze_source("def broken(:") == []
