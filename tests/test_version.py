"""Version tracking: one source of truth, visible everywhere, always bumped."""

import importlib.util
import re
import sys
from importlib.metadata import version as dist_version
from pathlib import Path

import invariex

ROOT = Path(__file__).resolve().parent.parent
PEP440 = re.compile(r"^\d+\.\d+\.\d+(?:(a|b|rc)\d+)?(?:\.post\d+)?(?:\.dev\d+)?$")


def _load_bump(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "bump_version", ROOT / "scripts" / "bump_version.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_version_is_pep440():
    assert PEP440.match(invariex.__version__), invariex.__version__


def test_installed_metadata_matches_module():
    # The wheel/sdist version comes from invariex/__init__.py (hatch dynamic
    # version), so an installed copy can never disagree with the module.
    assert dist_version("invariex") == invariex.__version__


def test_bump_refuses_to_keep_current_version(tmp_path, monkeypatch, capsys):
    mod = _load_bump(tmp_path)
    init = tmp_path / "__init__.py"
    init.write_text('__version__ = "0.2.0"\n', encoding="utf-8")
    monkeypatch.setattr(mod, "INIT", init)
    monkeypatch.setattr(sys, "argv", ["bump_version.py", "0.2.0"])
    assert mod.main() == 1
    assert init.read_text(encoding="utf-8") == '__version__ = "0.2.0"\n'


def test_bump_writes_new_version(tmp_path, monkeypatch):
    mod = _load_bump(tmp_path)
    init = tmp_path / "__init__.py"
    init.write_text('__version__ = "0.2.0"\n', encoding="utf-8")
    monkeypatch.setattr(mod, "INIT", init)
    monkeypatch.setattr(sys, "argv", ["bump_version.py", "patch"])
    assert mod.main() == 0
    assert '__version__ = "0.2.1"' in init.read_text(encoding="utf-8")


def test_bump_rejects_non_version(tmp_path, monkeypatch):
    mod = _load_bump(tmp_path)
    init = tmp_path / "__init__.py"
    init.write_text('__version__ = "0.2.0"\n', encoding="utf-8")
    monkeypatch.setattr(mod, "INIT", init)
    monkeypatch.setattr(sys, "argv", ["bump_version.py", "next"])
    assert mod.main() == 2
