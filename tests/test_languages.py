import pytest

from invariex.languages import (
    GENERIC_REPRO,
    LANGUAGES,
    all_languages,
    detect_languages,
    for_extension,
    get,
)


def test_registry_is_nonempty_and_has_rust():
    assert any(lang.key == "rust" for lang in LANGUAGES)
    assert get("rust").name == "Rust"
    assert get("C++").key == "cpp"  # match by display name too
    assert get("nonsense") is None


def test_every_language_has_a_repro_backend():
    for lang in all_languages():
        assert lang.repro_backends, f"{lang.key} has no repro backend"
        assert lang.tier in {"first-class", "generic"}


def test_extension_lookup():
    assert for_extension(".rs").key == "rust"
    assert for_extension("go").key == "go"  # leading dot optional
    assert for_extension(".unknownext") is None


@pytest.mark.parametrize("ext,key", [(".rs", "rust"), (".go", "go"), (".py", "python")])
def test_common_extensions_map(ext, key):
    assert for_extension(ext).key == key


def test_detect_languages(tmp_path):
    (tmp_path / "a.rs").write_text("fn main() {}")
    (tmp_path / "b.rs").write_text("fn x() {}")
    (tmp_path / "c.go").write_text("package main")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "ignored.js").write_text("// skip me")
    found = dict((lang.key, n) for lang, n in detect_languages(tmp_path))
    assert found["rust"] == 2
    assert found["go"] == 1
    assert "javascript" not in found  # node_modules skipped


def test_generic_languages_use_fallback_repro():
    ruby = get("ruby")
    assert ruby.tier == "generic"
    assert GENERIC_REPRO in ruby.repro_backends
