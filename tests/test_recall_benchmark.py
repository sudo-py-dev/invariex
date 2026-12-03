import json

from invariex.recallbench import ROOT, format_table, recall, run_all, run_gaps


def test_recall_does_not_drop_and_fixed_variants_stay_clean():
    results = run_all()
    table = format_table(results)
    base = json.loads((ROOT / "baseline.json").read_text())["min_recall"]
    assert len(results) >= 10, table
    assert recall(results) >= base, "recall dropped:\n" + table
    assert not [r.id for r in results if r.flagged_fixed], "false positive on fixed code:\n" + table


def test_every_case_has_provenance_and_both_files():
    for c in json.loads((ROOT / "manifest.json").read_text())["cases"]:
        assert c["provenance"].startswith("written from"), c["id"]
        assert (ROOT / "cases" / c["id"] / "pre.py").is_file()
        assert (ROOT / "cases" / c["id"] / "fixed.py").is_file()


def test_known_gaps_match_current_engine_behavior():
    changed = [g for g in run_gaps() if not g.as_expected]
    assert not changed, "gap outcomes changed: " + ", ".join(
        f"{g.id} expected {g.expected}, observed {g.observed}" for g in changed
    )
