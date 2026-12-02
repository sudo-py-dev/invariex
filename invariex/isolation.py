"""Transaction isolation anomalies, Elle style, from recorded histories.

A history is a list of transactions in commit order. Each transaction is
``{"id": str, "ops": [["r", key, value], ["w", key, value], ...], "committed": bool}``.
``value`` is what was read (None for the initial, unwritten state) or what was written.

Assumptions (stated in every result): the list order is the commit order, so it gives
each key's version order unless ``version_order`` ({key: [values oldest first]}) is
given; every value written to a key is distinct (use the writer's id); a read returns a
value some transaction wrote, or None for the initial state.

Dependency edges, for each key: ``ww`` from a version's writer to the next version's
writer, ``wr`` from a version's writer to a reader of it, ``rw`` (anti-dependency) from a
reader of a version to the writer of the next version. Cycles are named by the weakest
anomaly they show:

- ``G0``       a cycle of ww edges only (dirty write).
- ``G1a``      a read of a value written by an aborted transaction.
- ``G1c``      a cycle of ww and wr edges (circular information flow).
- ``G-single`` a cycle with exactly one rw edge (read skew, lost update).
- ``G2``       a cycle with two or more rw edges (write skew).

``lost_update`` is reported when two committed transactions read the same version of a
key and both write it. Absence of a cycle in a history is NOT a proof of isolation: it
says only that this recorded history has none.
"""

from __future__ import annotations

import sqlite3
import tempfile
import threading
import time
from collections import defaultdict
from itertools import pairwise
from pathlib import Path
from typing import Any

ANOMALIES = ("G0", "G1a", "G1c", "G-single", "G2", "lost_update")


def _norm(history: list[dict]) -> list[dict]:
    if not isinstance(history, list) or not history:
        raise ValueError("history must be a non-empty list of transactions")
    out, seen = [], set()
    for t in history:
        if not isinstance(t, dict) or "id" not in t or not isinstance(t.get("ops"), list):
            raise ValueError("each transaction needs an id and an ops list")
        tid = str(t["id"])
        if tid in seen:
            raise ValueError(f"duplicate transaction id {tid}")
        seen.add(tid)
        ops = []
        for op in t["ops"]:
            if not isinstance(op, (list, tuple)) or len(op) != 3 or op[0] not in ("r", "w"):
                raise ValueError(f"bad op in {tid}: {op!r}")
            ops.append((op[0], str(op[1]), op[2]))
        out.append({"id": tid, "ops": ops, "committed": bool(t.get("committed", True))})
    return out


def build_graph(
    history: list[dict], version_order: dict[str, list] | None = None
) -> tuple[dict[tuple[str, str], list[dict]], list[dict]]:
    """Edges ``{(a, b): [{"type", "key"}...]}`` and G1a/validity problems."""
    txns = _norm(history)
    committed = [t for t in txns if t["committed"]]
    problems: list[dict] = []
    writer: dict[tuple[str, Any], str] = {}
    aborted_w: dict[tuple[str, Any], str] = {}
    versions: dict[str, list[tuple[Any, str]]] = defaultdict(list)  # key -> [(value, writer)]
    for t in txns:
        for kind, key, val in t["ops"]:
            if kind != "w":
                continue
            if (key, val) in writer or (key, val) in aborted_w:
                raise ValueError(f"value {val!r} written twice to {key!r}; writes must be unique")
            if t["committed"]:
                writer[(key, val)] = t["id"]
                versions[key].append((val, t["id"]))
            else:
                aborted_w[(key, val)] = t["id"]
    for key, order in (version_order or {}).items():
        by_val = dict(versions.get(key, []))
        if sorted(map(repr, order)) != sorted(map(repr, by_val)):
            raise ValueError(f"version_order for {key!r} must list each committed write once")
        versions[key] = [(v, by_val[v]) for v in order]
    pos = {k: {v: i for i, (v, _) in enumerate(vs)} for k, vs in versions.items()}
    edges: dict[tuple[str, str], list[dict]] = defaultdict(list)

    def add(a: str, b: str, typ: str, key: str) -> None:
        if a != b:
            edges[(a, b)].append({"type": typ, "key": key})

    for key, vs in versions.items():
        for (_, a), (_, b) in pairwise(vs):
            add(a, b, "ww", key)
    for t in committed:
        for kind, key, val in t["ops"]:
            if kind != "r":
                continue
            if val is not None and (key, val) in aborted_w:
                problems.append(
                    {
                        "anomaly": "G1a",
                        "txns": [aborted_w[(key, val)], t["id"]],
                        "key": key,
                        "detail": f"{t['id']} read {val!r} on {key}, written by aborted "
                        f"{aborted_w[(key, val)]}",
                    }
                )
                continue
            if val is not None and (key, val) not in writer:
                raise ValueError(f"{t['id']} read {val!r} on {key!r}, which nobody wrote")
            vs = versions.get(key, [])
            i = -1 if val is None else pos[key][val]
            if i >= 0:
                add(vs[i][1], t["id"], "wr", key)
            if i + 1 < len(vs):
                add(t["id"], vs[i + 1][1], "rw", key)
    return edges, problems


def _path(adj: dict[str, list[str]], src: str, dst: str) -> list[str] | None:
    """Shortest path src -> dst (BFS), including both ends; None if there is none."""
    prev = {src: None}
    queue = [src]
    for n in queue:
        for m in adj.get(n, []):
            if m not in prev:
                prev[m] = n
                if m == dst:
                    path = [m]
                    while prev[path[-1]] is not None:
                        path.append(prev[path[-1]])
                    return path[::-1]
                queue.append(m)
    return None


def _adj(edges, types: set[str]) -> dict[str, list[str]]:
    adj: dict[str, list[str]] = defaultdict(list)
    for (a, b), lst in edges.items():
        if any(e["type"] in types for e in lst):
            adj[a].append(b)
    return adj


def _label(edges, a: str, b: str, types: set[str]) -> dict:
    e = next(e for e in edges[(a, b)] if e["type"] in types)
    return {"from": a, "to": b, **e}


def _cycle_edges(edges, cyc: list[str], types: set[str]) -> list[dict]:
    return [_label(edges, a, b, types) for a, b in zip(cyc, cyc[1:] + cyc[:1], strict=True)]


def find_anomalies(history: list[dict], version_order: dict[str, list] | None = None) -> dict:
    """Classify the anomalies in ``history``. Returns a counterexample-shaped report."""
    txns = _norm(history)
    edges, problems = build_graph(history, version_order)
    found: list[dict] = list(problems)
    ww, wrww = {"ww"}, {"ww", "wr"}
    ids = [t["id"] for t in txns if t["committed"]]
    for a in ids:  # G0: a ww cycle through a
        for b in _adj(edges, ww).get(a, []):
            back = _path(_adj(edges, ww), b, a)
            if back and a == min(back):
                cyc = back
                found.append({"anomaly": "G0", "txns": cyc, "edges": _cycle_edges(edges, cyc, ww)})
    g0 = {frozenset(f["txns"]) for f in found if f["anomaly"] == "G0"}
    seen_c: set[frozenset] = set()
    for a in ids:  # G1c: a cycle in ww+wr that is not pure ww
        for b in _adj(edges, wrww).get(a, []):
            back = _path(_adj(edges, wrww), b, a)
            if back and a == min(back) and frozenset(back) not in g0:
                if frozenset(back) in seen_c:
                    continue
                seen_c.add(frozenset(back))
                found.append(
                    {"anomaly": "G1c", "txns": back, "edges": _cycle_edges(edges, back, wrww)}
                )
    covered = g0 | seen_c
    full = {"ww", "wr", "rw"}
    done: set[frozenset] = set()
    for (a, b), lst in sorted(edges.items()):  # one rw edge plus a ww/wr path back
        if not any(e["type"] == "rw" for e in lst):
            continue
        back = _path(_adj(edges, wrww), b, a)
        if back:
            cyc = [a, *back[:-1]]
            key = frozenset(cyc)
            if key in done:
                continue
            done.add(key)
            es = _cycle_edges(edges, cyc, full)
            es[0] = _label(edges, a, b, {"rw"})
            found.append({"anomaly": "G-single", "txns": cyc, "edges": es})
    # G2: remaining cycles in the full graph (two or more rw edges)
    for a in ids:
        for b in _adj(edges, full).get(a, []):
            back = _path(_adj(edges, full), b, a)
            if not back or a != min(back):
                continue
            key = frozenset(back)
            if key in covered or key in done:
                continue
            done.add(key)
            es = _cycle_edges(edges, back, full)
            if sum(e["type"] == "rw" for e in es) >= 2:
                found.append({"anomaly": "G2", "txns": back, "edges": es})
    lost = _lost_updates(txns)
    found.extend(lost)
    return _report(txns, found)


def _lost_updates(txns: list[dict]) -> list[dict]:
    readers: dict[tuple[str, Any], list[str]] = defaultdict(list)
    for t in txns:
        if not t["committed"]:
            continue
        wrote = {k for kind, k, _ in t["ops"] if kind == "w"}
        for kind, key, val in t["ops"]:
            if kind == "r" and key in wrote:
                readers[(key, val)].append(t["id"])
    out = []
    for (key, val), ids in readers.items():
        ids = sorted(set(ids))
        if len(ids) >= 2:
            out.append(
                {
                    "anomaly": "lost_update",
                    "txns": ids,
                    "key": key,
                    "detail": f"{', '.join(ids)} all read {key}={val!r} and each wrote {key}, so "
                    "all but one write was based on a stale read",
                }
            )
    return out


def _report(txns: list[dict], found: list[dict]) -> dict:
    bound = (
        f"{len(txns)} transactions ({sum(t['committed'] for t in txns)} committed); "
        "list order taken as commit order; unique writes assumed; only this history checked"
    )
    kinds = sorted({f["anomaly"] for f in found}, key=ANOMALIES.index)
    if not found:
        return {"ok": True, "verdict": "no_anomaly_found", "anomalies": [], "bound": bound}
    first = found[0]
    trace = []
    for e in first.get("edges", []):
        trace.append(
            {"thread": e["from"], "op": f"{e['type']} on {e['key']} -> {e['to']}", "kind": "edge"}
        )
    return {
        "ok": False,
        "verdict": "anomaly",
        "kinds": kinds,
        "anomalies": found,
        "violated": "; ".join(f"{f['anomaly']} among {', '.join(f['txns'])}" for f in found[:4]),
        "trace": trace,
        "bound": bound,
    }


# ---- recording a SQLite read-modify-write -------------------------------------------


def sqlite_rmw_history(immediate: bool, workers: int = 4, rounds: int = 3) -> list[dict]:
    """Record real SQLite transactions doing read-modify-write on one counter row.

    Each worker reads ``last`` (the id of the last writer), waits a moment, then writes its
    own id to ``last`` and appends it to a log table in the same transaction; the log order
    is the true commit order. ``immediate=False`` reads outside any write lock (Python's
    sqlite3 starts a transaction only at the first write), so reads go stale.
    ``immediate=True`` wraps each read-modify-write in BEGIN IMMEDIATE.
    """
    if not 2 <= workers <= 16 or not 1 <= rounds <= 20:
        raise ValueError("workers must be 2..16 and rounds 1..20")
    with tempfile.TemporaryDirectory(prefix="invariex-iso-") as d:
        path = str(Path(d) / "db.sqlite")
        init = sqlite3.connect(path, isolation_level=None)
        init.execute("CREATE TABLE c(k TEXT PRIMARY KEY, last TEXT)")
        init.execute("INSERT INTO c VALUES('x', NULL)")
        init.execute("CREATE TABLE log(seq INTEGER PRIMARY KEY AUTOINCREMENT, txid TEXT)")
        init.close()
        reads: dict[str, Any] = {}
        barrier = threading.Barrier(workers)

        def worker(w: int) -> None:
            con = sqlite3.connect(path, timeout=30, isolation_level=None)
            for r in range(rounds):
                tid = f"t{w}_{r}"
                try:
                    barrier.wait(timeout=30)
                except threading.BrokenBarrierError:
                    return
                for _ in range(200):
                    try:
                        if immediate:
                            con.execute("BEGIN IMMEDIATE")
                        v = con.execute("SELECT last FROM c WHERE k='x'").fetchone()[0]
                        time.sleep(0.02)
                        if not immediate:
                            con.execute("BEGIN")
                        con.execute("UPDATE c SET last=? WHERE k='x'", (tid,))
                        con.execute("INSERT INTO log(txid) VALUES(?)", (tid,))
                        con.execute("COMMIT")
                        reads[tid] = v
                        break
                    except sqlite3.OperationalError:
                        try:
                            con.execute("ROLLBACK")
                        except sqlite3.OperationalError:
                            pass
                        time.sleep(0.005)
            con.close()

        ts = [threading.Thread(target=worker, args=(w,)) for w in range(workers)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        con = sqlite3.connect(path)
        order = [row[0] for row in con.execute("SELECT txid FROM log ORDER BY seq")]
        con.close()
    return [
        {"id": tid, "ops": [["r", "x", reads[tid]], ["w", "x", tid]], "committed": True}
        for tid in order
        if tid in reads
    ]
