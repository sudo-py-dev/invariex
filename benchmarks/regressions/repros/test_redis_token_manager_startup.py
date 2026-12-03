"""Reproduction: TokenManager.start schedules onto a loop running in another thread unsafely.

Forced order: the background loop thread reaches run_forever before start() schedules
the initial renewal. asyncio debug mode is the detector: it raises when a non-thread-safe
loop method is called from a thread other than the loop's own.
Invariant: start() only touches the background loop through thread-safe calls.
"""

import asyncio
import threading
import time
from datetime import datetime, timezone
from unittest.mock import Mock

from redis.auth import token_manager as tm
from redis.auth.idp import IdentityProviderInterface
from redis.auth.token import SimpleToken


def test_start_schedules_thread_safely(monkeypatch):
    monkeypatch.setenv("PYTHONASYNCIODEBUG", "1")
    real_new_loop = asyncio.new_event_loop
    loops = []

    def new_loop():
        loop = real_new_loop()
        loop.set_debug(True)
        loops.append(loop)
        return loop

    monkeypatch.setattr(tm.asyncio, "new_event_loop", new_loop)
    real_start = threading.Thread.start

    def start_then_wait_running(self):
        real_start(self)
        deadline = time.monotonic() + 5
        while loops and not loops[-1].is_running() and time.monotonic() < deadline:
            time.sleep(0.001)

    monkeypatch.setattr(tm.threading.Thread, "start", start_then_wait_running)

    now = datetime.now(timezone.utc).timestamp() * 1000
    idp = Mock(spec=IdentityProviderInterface)
    idp.request_token.return_value = SimpleToken("v", now + 100_000, now, {"oid": "t"})
    listener = tm.CredentialsListener()
    listener.on_next = lambda token: None
    listener.on_error = lambda e: None
    mgr = tm.TokenManager(idp, tm.TokenManagerConfig(0.7, 0, 1000, tm.RetryPolicy(1, 10)))

    errors = []

    def run():
        try:
            mgr.start(listener)
        except BaseException as e:
            errors.append(e)

    t = threading.Thread(target=run, daemon=True)
    real_start(t)
    t.join(5)
    mgr.stop()
    assert not t.is_alive(), "start() never returned"
    assert not errors, f"start() failed: {errors[0]!r}"
