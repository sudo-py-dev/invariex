"""Unsynchronized read-modify-write on state threads share: found cases and guard cases."""

from __future__ import annotations

import pytest

from invariex.sharedstate import analyze_source


def names(src):
    return sorted((i.kind, i.name) for i in analyze_source(src))


# ---- shapes that were silent before -----------------------------------------------

GLOBAL_COUNTER = """
import threading
count = 0

def work():
    global count
    for _ in range(1000):
        count += 1

threads = [threading.Thread(target=work) for _ in range(4)]
for t in threads: t.start()
"""

CLASS_COUNTER = """
import threading

class Stats:
    def __init__(self):
        self.hits = 0
    def record(self):
        self.hits += 1
    def run_many(self):
        ts = [threading.Thread(target=self.record) for _ in range(8)]
        for t in ts: t.start()
"""

EXECUTOR = """
from concurrent.futures import ThreadPoolExecutor
total = 0

def add(x):
    global total
    total = total + x

def main(xs):
    with ThreadPoolExecutor() as pool:
        list(pool.map(add, xs))
"""

DICT_COUNT = """
import threading
seen = {}

def work(k):
    seen[k] = seen.get(k, 0) + 1

def go():
    for k in "abc":
        threading.Thread(target=work, args=(k,)).start()
"""

HELPER = """
import threading
n = 0

def bump():
    global n
    n += 1

def work():
    bump()

for _ in range(3):
    threading.Thread(target=work).start()
"""

THREAD_SUBCLASS = """
import threading
hits = 0

class W(threading.Thread):
    def run(self):
        global hits
        hits += 1
"""

TWO_STARTS = """
import threading
n = 0

def work():
    global n
    n += 1

threading.Thread(target=work).start()
threading.Thread(target=work).start()
"""

WRITTEN_ELSEWHERE = """
import threading
n = 0

def work():
    global n
    n += 1

def reset_and_bump():
    global n
    n += 1

threading.Thread(target=work).start()
"""


@pytest.mark.parametrize(
    "src, expected",
    [
        (GLOBAL_COUNTER, [("global", "count")]),
        (CLASS_COUNTER, [("field", "self.hits")]),
        (EXECUTOR, [("global", "total")]),
        (DICT_COUNT, [("global", "seen")]),
        (HELPER, [("global", "n")]),
        (THREAD_SUBCLASS, [("global", "hits")]),
        (TWO_STARTS, [("global", "n")]),
        (WRITTEN_ELSEWHERE, [("global", "n")]),
    ],
)
def test_unguarded_read_modify_write_is_found(src, expected):
    assert names(src) == expected


def test_issue_text_names_the_line_and_function():
    (issue,) = analyze_source(GLOBAL_COUNTER)
    assert issue.line == 8 and issue.function == "work"
    assert "without a lock" in issue.text()


# ---- guard cases: these must stay silent --------------------------------------------

LOCKED_GLOBAL = """
import threading
count = 0
lock = threading.Lock()

def work():
    global count
    with lock:
        count += 1

for _ in range(4):
    threading.Thread(target=work).start()
"""

LOCKED_FIELD = """
import threading

class C:
    def __init__(self):
        self.n = 0
        self._lock = threading.Lock()
    def bump(self):
        with self._lock:
            self.n += 1
    def go(self):
        for _ in range(4):
            threading.Thread(target=self.bump).start()
"""

LOCK_IN_CALLER = """
import threading
n = 0
lk = threading.Lock()

def bump():
    global n
    n += 1

def work():
    with lk:
        bump()

for _ in range(4):
    threading.Thread(target=work).start()
"""

ACQUIRE_RELEASE = """
import threading
n = 0
lk = threading.Lock()

def work():
    global n
    lk.acquire()
    try:
        n += 1
    finally:
        lk.release()

for _ in range(4):
    threading.Thread(target=work).start()
"""

SINGLE_THREAD_ONLY_WRITER = """
import threading
n = 0

def work():
    global n
    n += 1

threading.Thread(target=work).start()
"""

LOCAL_ONLY = """
import threading

def work():
    n = 0
    for _ in range(10):
        n += 1
    return n

for _ in range(4):
    threading.Thread(target=work).start()
"""

NO_THREADS = """
count = 0

def work():
    global count
    count += 1
"""

NOT_A_GLOBAL = """
import threading

def work():
    total = 0
    total += 1

for _ in range(4):
    threading.Thread(target=work).start()
"""

SINGLE_APPEND = """
import threading
items = []

def work(x):
    items.append(x)

for i in range(4):
    threading.Thread(target=work, args=(i,)).start()
"""


@pytest.mark.parametrize(
    "src",
    [
        LOCKED_GLOBAL,
        LOCKED_FIELD,
        LOCK_IN_CALLER,
        ACQUIRE_RELEASE,
        SINGLE_THREAD_ONLY_WRITER,
        LOCAL_ONLY,
        NO_THREADS,
        NOT_A_GLOBAL,
        SINGLE_APPEND,
    ],
)
def test_guarded_or_single_writer_code_is_not_reported(src):
    assert analyze_source(src) == []


def test_unparseable_source_is_empty_not_a_crash():
    assert analyze_source("def broken(:\n") == []
