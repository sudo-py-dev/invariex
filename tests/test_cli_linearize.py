import json

import pytest

from invariex.cli import build_parser, main
from invariex.sandbox import _probe_bwrap

HARNESS = """
import time

class Counter:
    def __init__(self):
        self.v = 0
    def incr(self):
        x = self.v
        {delay}
        self.v = x + 1
        return self.v

def make():
    return Counter()

def apply(obj, op, args):
    return getattr(obj, op)()

def generate(rng):
    return [[["incr", None]] * 2 for _ in range(3)]
"""


def test_parser_has_linearize_flags():
    a = build_parser().parse_args(
        ["linearize", "h.py", "--real", "go run .", "--rounds", "7", "--seed", "3"]
    )
    assert (a.module, a.real, a.rounds, a.seed) == ("h.py", "go run .", 7, 3)


def test_missing_harness_file_returns_2(capsys, tmp_path):
    assert main(["linearize", str(tmp_path / "nope.py")]) == 2


@pytest.mark.sandbox
@pytest.mark.skipif(not _probe_bwrap(), reason="bubblewrap not usable here")
def test_cli_finds_race_and_passes_locked(tmp_path, capsys):
    racy = tmp_path / "racy.py"
    racy.write_text(HARNESS.format(delay="time.sleep(0.0005)"))
    assert main(["linearize", str(racy), "--rounds", "50", "--seed", "1", "--json"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["data"]["status"] == "violation"

    safe = tmp_path / "safe.py"
    safe.write_text(
        HARNESS.format(delay="pass")
        .replace("import time", "import threading\n_L = threading.Lock()")
        .replace(
            "        x = self.v\n        pass\n        self.v = x + 1\n        return self.v",
            "        with _L:\n            self.v += 1\n            return self.v",
        )
    )
    assert main(["linearize", str(safe), "--rounds", "30"]) == 0
    assert "LINEARIZABLE" in capsys.readouterr().out
