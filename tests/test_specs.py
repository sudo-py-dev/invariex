import pytest

from invariex.checker import check
from invariex.specs import BUILTIN_SPECS, list_specs, load_model


def test_list_specs_matches_registry():
    found = {s.split(".")[-1] for s in list_specs()}
    assert set(BUILTIN_SPECS) <= found


@pytest.mark.parametrize("name", sorted(BUILTIN_SPECS))
def test_every_builtin_spec_finds_its_bug(name):
    res = check(load_model(name))
    assert res.ok is False, f"{name} should expose its planted bug"
    assert res.trace


def test_load_model_by_short_name_and_path_agree():
    a = load_model("toctou")
    b = load_model("invariex.specs.toctou")
    assert a.name == b.name == "toctou"


def test_load_model_bad_name():
    with pytest.raises((ImportError, ValueError)):
        load_model("invariex.specs.does_not_exist")


def test_load_model_refuses_outside_module_path():
    import pytest

    from invariex.specs import load_model

    for bad in ("os", "json", "tests.conftest", "invariex.checker", "invariex.specs.nope", "../x"):
        with pytest.raises(ValueError):
            load_model(bad)
