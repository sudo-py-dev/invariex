"""Deep hunts: the per-target check plan and the coverage report."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from invariex.deep import (
    _mentions,
    coverage,
    coverage_markdown,
    plan_target,
    plan_targets,
    render_coverage,
    render_plan,
)
from invariex.mcp.handlers import dispatch
from invariex.targets import Target


def _target(repo: Path, name: str, text: str, language: str, **signals: int) -> Target:
    (repo / name).write_text(text)
    return Target(
        name, language=language, signals={k.replace("_", "-"): v for k, v in signals.items()}
    )


# ---- planning ------------------------------------------------------------------


def test_http_handler_with_money_gets_request_races_first(tmp_path):
    t = _target(
        tmp_path,
        "api.ts",
        "app.post('/redeem', async (req, res) => { if (balance >= 0) await charge(coupon) })",
        "TypeScript",
        async_check_act=1,
    )
    p = plan_target(str(tmp_path), t)
    assert p.security
    assert {"find_variants", "run_check", "check_model_sanity", "run_http_race"} <= set(p.engines)
    # TypeScript: no GIL-off stress and no Python-only engines.
    assert not {"run_stress", "run_linearizability", "mine_invariants"} & set(p.engines)


def test_each_kind_of_code_gets_its_engine(tmp_path):
    db = plan_target(
        str(tmp_path),
        _target(tmp_path, "db.py", "cur.execute('UPDATE acct SET bal = ?')", "Python"),
    )
    assert "run_isolation" in db.engines and "mine_invariants" in db.engines
    durable = plan_target(
        str(tmp_path),
        _target(tmp_path, "wal.go", "f.Sync(); os.rename(tmp, dst)\nfsync(fd)", "Go"),
    )
    assert {"run_crash_points", "run_with_faults"} <= set(durable.engines)
    threads = plan_target(
        str(tmp_path), _target(tmp_path, "pool.py", "x = 1", "Python", lock=2, thread_task=1)
    )
    assert {"run_stress", "run_linearizability"} <= set(threads.engines)
    nodes = plan_target(
        str(tmp_path), _target(tmp_path, "raft.rs", "fn tick() {}", "Rust", distributed=3)
    )
    assert {"run_simulation", "run_with_faults"} <= set(nodes.engines)


def test_one_stray_word_is_not_a_security_target(tmp_path):
    one = plan_target(str(tmp_path), _target(tmp_path, "a.py", "# no charge here", "Python"))
    author = plan_target(
        str(tmp_path), _target(tmp_path, "b.py", "author = 'x'  # authors list", "Python")
    )
    two = plan_target(
        str(tmp_path), _target(tmp_path, "c.py", "def login(password): ...", "Python")
    )
    assert not one.security and not author.security and two.security


def test_plan_skips_non_code_and_tests_and_puts_security_first(tmp_path):
    plain = _target(tmp_path, "plain.py", "x = 1", "Python", lock=1)
    secure = _target(tmp_path, "pay.py", "def refund(balance): ...", "Python", lock=1)
    license_ = _target(tmp_path, "LICENSE", "permission to transfer", "")
    test = _target(tmp_path, "test_x.py", "def test(): pass", "Python")
    test.is_test = True
    cpp = _target(tmp_path, "q.cc", "std::mutex m;", "C++", lock=1)
    plans = plan_targets(str(tmp_path), [plain, license_, test, secure, cpp])
    assert [p.path for p in plans] == ["pay.py", "plain.py", "q.cc"]
    assert "run_stress" in plans[2].engines  # C++ normalised to cpp


def test_render_plan_flags_engines_the_profile_hides(tmp_path):
    p = plan_target(str(tmp_path), _target(tmp_path, "s.js", "app.get('/x', h)", "JavaScript"))
    text = render_plan([p], listed={"invariex_find_variants"})
    assert "run_http_race" in text and "not listed in this tool profile" in text
    assert "INVARIEX_MCP_TOOLS=all" in text


# ---- coverage ------------------------------------------------------------------


def _plan(tmp_path):
    return [
        plan_target(
            str(tmp_path),
            _target(tmp_path, "api.ts", "app.post('/x', h); fsync(fd)", "TypeScript"),
        )
    ]


def test_coverage_marks_ran_elsewhere_and_not_run(tmp_path):
    plans = _plan(tmp_path)
    transcript = [
        {"tool": "find_variants", "input": {"file": "api.ts", "line": 3}, "out": {"ok": True}},
        {"tool": "run_http_race", "input": {"server_command": "npm start"}, "out": {"ok": True}},
        {"tool": "log_revision", "input": {}, "out": "revision 1/5 logged"},  # a string out
        {
            "tool": "run_test",
            "input": {"command": "node t.mjs"},
            "out": {"ok": False, "env_error": "program not found: node"},
        },
    ]
    cov = coverage(transcript, plans)
    rows = {r["engine"]: r["status"] for r in cov["targets"][0]["checks"]}
    assert rows["find_variants"] == "ran"
    assert rows["run_http_race"] == "ran_elsewhere"
    assert rows["run_crash_points"] == "not_run"
    assert cov["env_errors"] == 1 and cov["complete"] is False
    text = "\n".join(render_coverage(cov))
    assert "NOT run" in text and "run_crash_points" in text and "ENV_ERROR" in text
    md = coverage_markdown(cov)
    assert "## Coverage" in md and "Incomplete" in md


def test_coverage_is_complete_when_every_planned_check_ran(tmp_path):
    plans = _plan(tmp_path)
    transcript = [
        {"tool": e, "input": {"path": "api.ts"}, "out": {"ok": True}} for e in plans[0].engines
    ]
    cov = coverage(transcript, plans)
    assert cov["complete"] and not cov["targets"][0]["not_run"]


def test_standard_session_still_reports_engine_calls():
    cov = coverage([{"tool": "run_check", "input": {}, "out": {"ok": True}}], [])
    assert cov["engine_calls"] == {"run_check": 1} and cov["complete"]
    assert "No check plan" in coverage_markdown(cov)


# ---- through the MCP session ---------------------------------------------------


def _session_env(tmp_path, monkeypatch):
    monkeypatch.setenv("INVARIEX_ALLOWED_ROOTS", str(tmp_path))
    monkeypatch.setenv("INVARIEX_DB_PATH", str(tmp_path / "state.db"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "acct.py").write_text(
        "import threading\nlock = threading.Lock()\n"
        "def withdraw(balance, amount):\n"
        "    if balance >= amount:\n"
        "        return balance - amount\n"
    )
    return repo


def _sid(out):
    return out["content"][0]["text"].splitlines()[0].split(": ", 1)[1]


def test_deep_session_plans_then_reports_coverage(tmp_path, monkeypatch):
    repo = _session_env(tmp_path, monkeypatch)
    start = dispatch("invariex_session_start", {"repo": str(repo), "depth": "deep"})
    text = start["content"][0]["text"]
    assert "Check plan (deep hunt)" in text and "acct.py" in text and "DEEP HUNT" in text
    sid = _sid(start)
    dispatch("invariex_find_variants", {"session": sid, "file": "acct.py", "line": 4})
    fin = dispatch("invariex_session_finish", {"session": sid})["content"][0]["text"]
    assert "coverage:" in fin and "acct.py" in fin and "NOT run" in fin
    cov_path = fin.split("coverage=", 1)[1].split(",")[0].strip()
    cov = json.loads(Path(cov_path).read_text())
    assert cov["targets"][0]["path"] == "acct.py" and cov["complete"] is False
    md = next(Path(cov_path).parent.glob("*.md"))
    assert "## Coverage" in md.read_text()


def test_standard_session_has_no_plan_but_still_writes_coverage(tmp_path, monkeypatch):
    repo = _session_env(tmp_path, monkeypatch)
    start = dispatch("invariex_session_start", {"repo": str(repo)})
    assert "Check plan" not in start["content"][0]["text"]
    fin = dispatch("invariex_session_finish", {"session": _sid(start)})["content"][0]["text"]
    assert "coverage: engine calls: none" in fin and "coverage=" in fin


# ---- coverage must not overstate -------------------------------------------------


def _row(tmp_path, transcript, engine="find_variants"):
    cov = coverage(transcript, _plan(tmp_path))
    return cov, {r["engine"]: r["status"] for r in cov["targets"][0]["checks"]}[engine]


def test_ran_elsewhere_is_not_counted_as_done(tmp_path):
    transcript = [
        {"tool": "run_http_race", "input": {"server_command": "npm start"}, "out": {"ok": True}}
    ]
    cov, status = _row(tmp_path, transcript, "run_http_race")
    assert status == "ran_elsewhere"
    assert cov["targets"][0]["unconfirmed"] == ["run_http_race"]
    assert cov["complete"] is False
    assert "ran elsewhere only" in "\n".join(render_coverage(cov))
    assert "ran_elsewhere" in coverage_markdown(cov)


def test_one_engine_call_does_not_mark_every_target_ran(tmp_path):
    plans = _plan(tmp_path)
    transcript = [{"tool": "find_variants", "input": {"file": "other.ts"}, "out": {"ok": True}}]
    cov = coverage(transcript, plans)
    rows = {r["engine"]: r["status"] for r in cov["targets"][0]["checks"]}
    assert rows["find_variants"] == "ran_elsewhere"


def test_errored_and_env_error_calls_count_as_nothing(tmp_path):
    transcript = [
        {"tool": "find_variants", "input": {"file": "api.ts"}, "out": {"ok": False}},
        {
            "tool": "find_variants",
            "input": {"file": "api.ts"},
            "out": {"ok": True, "env_error": "program not found: node"},
        },
    ]
    cov, status = _row(tmp_path, transcript)
    assert status == "not_run"
    assert cov["failed_calls"] == 2
    assert "errored and are not counted" in "\n".join(render_coverage(cov))


@pytest.mark.parametrize(
    "value, named",
    [
        ("api.ts", True),
        ("src/api.ts", True),
        ("/work/src/api.ts", True),
        ("api.tsx", False),
        ("myapi.ts", False),
        ("a note about the api in prose", False),
        ("api", False),
    ],
)
def test_target_match_is_exact_not_a_substring(value, named):
    entry = {"tool": "find_variants", "input": {"file": value}}
    assert _mentions(entry, "api.ts") is named


def test_module_form_matches_only_the_dotted_path():
    entry = {"tool": "run_check", "input": {"spec_module": "pkg.accounts.ledger"}}
    assert _mentions(entry, "pkg/accounts/ledger.py") is True
    assert _mentions(entry, "pkg/ledger_other.py") is False
    assert _mentions({"tool": "x", "input": {"spec_module": "accounting"}}, "acct.py") is False


def test_nested_inputs_are_searched():
    entry = {"tool": "run_stress", "input": {"cfg": {"files": ["src/api.ts"]}}}
    assert _mentions(entry, "api.ts") is True
