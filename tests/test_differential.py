import json
import sys

from invariex.differential import RealError, SubprocessReal, run_differential
from invariex.tools import registry


def _gen(rng):
    return rng.randint(0, 100)


def test_matching_model_is_validated():
    rep = run_differential(lambda x: x * 2, lambda x: x + x, _gen, n=200, seed=1)
    assert rep.status == "validated"
    assert rep.total == 200 and rep.mismatch_count == 0


def test_mismatch_is_reported_with_cases():
    rep = run_differential(lambda x: min(x, 50), lambda x: x, _gen, n=200, seed=1)
    assert rep.status == "mismatch"
    assert rep.mismatch_count > 0
    m = rep.mismatches[0]
    assert m["model"] != m["real"] and "case" in m


def test_boundary_cases_run_first_and_catch_edges():
    # Differs only at exactly 100, which random sampling may miss.
    rep = run_differential(
        lambda x: x,
        lambda x: x if x != 100 else -1,
        lambda r: r.randint(0, 5),
        n=10,
        boundary=[100],
    )
    assert rep.status == "mismatch"
    assert rep.mismatches[0]["case"] == 100


def test_same_seed_is_reproducible():
    a = run_differential(lambda x: x, lambda x: x % 7, _gen, n=50, seed=3)
    b = run_differential(lambda x: x, lambda x: x % 7, _gen, n=50, seed=3)
    assert a.mismatches == b.mismatches


def test_custom_compare():
    rep = run_differential(
        lambda x: float(x), lambda x: x + 1e-12, _gen, n=20, compare=lambda a, b: abs(a - b) < 1e-9
    )
    assert rep.status == "validated"


def test_crashing_real_side_is_unvalidated_not_ok():
    def boom(_):
        raise ValueError("nope")

    rep = run_differential(lambda x: x, boom, _gen, n=5)
    assert rep.status == "unvalidated"
    assert "ValueError" in rep.error


def test_zero_cases_is_unvalidated():
    assert run_differential(lambda x: x, lambda x: x, _gen, n=0).status == "unvalidated"


_ECHO_DOUBLE = "import json,sys;print(json.dumps([c*2 for c in json.load(sys.stdin)]))"


def test_subprocess_real_roundtrip(tmp_path):
    real = SubprocessReal(f'{sys.executable} -c "{_ECHO_DOUBLE}"', str(tmp_path))
    rep = run_differential(lambda x: x * 2, real, _gen, n=30)
    assert rep.status == "validated"


def test_subprocess_real_wrong_length_is_error(tmp_path):
    real = SubprocessReal(f"{sys.executable} -c \"print('[1]')\"", str(tmp_path))
    rep = run_differential(lambda x: x, real, _gen, n=5)
    assert rep.status == "unvalidated"
    assert "one output per case" in rep.error


def test_subprocess_real_missing_command(tmp_path):
    real = SubprocessReal("no-such-binary-xyz", str(tmp_path))
    rep = run_differential(lambda x: x, real, _gen, n=2)
    assert rep.status == "unvalidated"
    assert "no-such-binary-xyz" in rep.error


def test_subprocess_real_empty_command_rejected(tmp_path):
    try:
        SubprocessReal("   ", str(tmp_path))
    except RealError:
        return
    raise AssertionError("expected RealError")


def test_tool_reports_mismatch(tmp_path):
    (tmp_path / "harness_bad.py").write_text(
        "def model(x):\n    return x\n"
        "def real(x):\n    return x if x != 3 else 0\n"
        "def generate(rng):\n    return rng.randint(0, 5)\n"
        "BOUNDARY = [3]\n"
    )
    tool = registry["run_differential"](str(tmp_path))
    res = tool.run(module="harness_bad", n=20)
    assert res.ok and res.data["status"] == "mismatch"
    assert "MISMATCH" in res.content
    json.dumps(res.data)  # must be JSON-serialisable for the agent loop


def test_tool_validates_good_harness(tmp_path):
    (tmp_path / "harness_good.py").write_text(
        "def model(x):\n    return x + 1\n"
        "def real(x):\n    return 1 + x\n"
        "def generate(rng):\n    return rng.randint(0, 9)\n"
    )
    res = registry["run_differential"](str(tmp_path)).run(module="harness_good", n=20)
    assert res.data["status"] == "validated"


def test_tool_missing_harness(tmp_path):
    res = registry["run_differential"](str(tmp_path)).run(module="nope_not_here")
    assert not res.ok
