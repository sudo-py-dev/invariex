"""Isolation anomaly classification on synthetic histories, and a real SQLite pair."""

import pytest

from invariex.isolation import find_anomalies, sqlite_rmw_history
from invariex.tools import registry


def T(i, *ops, committed=True):
    return {"id": i, "ops": [list(o) for o in ops], "committed": committed}


def kinds(h):
    return set(find_anomalies(h).get("kinds", []))


def test_clean_serial_history():
    h = [T("a", ("w", "x", "a")), T("b", ("r", "x", "a"), ("w", "x", "b"))]
    rep = find_anomalies(h)
    assert rep["ok"] and rep["verdict"] == "no_anomaly_found" and "only" in rep["bound"]


def test_g0_write_cycle():
    h = [
        T("a", ("w", "x", "ax"), ("w", "y", "ay")),
        T("b", ("w", "x", "bx"), ("w", "y", "by")),
    ]
    assert not find_anomalies(h).get("kinds")  # same order on both keys: serial
    rep = find_anomalies(h, version_order={"x": ["ax", "bx"], "y": ["by", "ay"]})
    assert rep["kinds"] == ["G0"]  # a before b on x, b before a on y: a ww cycle


def test_g1a_aborted_read():
    h = [T("a", ("w", "x", "a"), committed=False), T("b", ("r", "x", "a"))]
    rep = find_anomalies(h)
    assert "G1a" in rep["kinds"] and rep["ok"] is False


def test_g1c_circular_information_flow():
    h = [
        T("a", ("r", "y", "b"), ("w", "x", "a")),
        T("b", ("r", "x", "a"), ("w", "y", "b")),
    ]
    assert "G1c" in kinds(h)


def test_g_single_read_skew():
    # t1 reads x old, then y new written by t2 which also wrote x: one rw edge closes a cycle.
    h = [
        T("w0", ("w", "x", "w0x"), ("w", "y", "w0y")),
        T("t2", ("w", "x", "t2x"), ("w", "y", "t2y")),
        T("t1", ("r", "x", "w0x"), ("r", "y", "t2y")),
    ]
    assert "G-single" in kinds(h)


def test_g2_write_skew():
    h = [
        T("w0", ("w", "x", "w0x"), ("w", "y", "w0y")),
        T("a", ("r", "x", "w0x"), ("r", "y", "w0y"), ("w", "x", "ax")),
        T("b", ("r", "x", "w0x"), ("r", "y", "w0y"), ("w", "y", "by")),
    ]
    rep = find_anomalies(h)
    assert "G2" in rep["kinds"] and "G-single" not in rep["kinds"]
    assert rep["trace"] and rep["bound"]


def test_lost_update():
    h = [
        T("w0", ("w", "x", "w0")),
        T("a", ("r", "x", "w0"), ("w", "x", "a")),
        T("b", ("r", "x", "w0"), ("w", "x", "b")),
    ]
    k = kinds(h)
    assert "lost_update" in k and "G-single" in k


@pytest.mark.parametrize(
    "bad",
    [
        [],
        [T("a", ("w", "x", "v")), T("b", ("w", "x", "v"))],
        [T("a", ("r", "x", "ghost"))],
        [T("a"), T("a")],
    ],
)
def test_bad_histories(bad):
    with pytest.raises(ValueError):
        find_anomalies(bad)


def test_sqlite_rmw_without_begin_immediate_is_caught():
    rep = find_anomalies(sqlite_rmw_history(immediate=False, workers=4, rounds=3))
    assert rep["ok"] is False
    assert "lost_update" in rep["kinds"]


def test_sqlite_rmw_with_begin_immediate_is_clean():
    rep = find_anomalies(sqlite_rmw_history(immediate=True, workers=4, rounds=3))
    assert rep["ok"] is True


def test_tool_reports_both():
    tool = registry["run_isolation"](".")
    bad = tool.run(scenario="sqlite_rmw", immediate=False)
    good = tool.run(scenario="sqlite_rmw", immediate=True)
    assert bad.data["ok"] is False and "ANOMALY" in bad.content
    assert good.data["ok"] is True and "not proof" in good.content
    assert not tool.run().ok
