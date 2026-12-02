# Recall benchmark

Ten small Python cases, each with `pre.py` (the bug) and `fixed.py` (the same code fixed).
`python -m invariex.recallbench` prints found/missed per case and exits 1 if recall drops
below `baseline.json` or any fixed variant is flagged. `tests/test_recall_benchmark.py` runs
it in CI.

## What is real and what is not

All ten cases are original code written from the description of a bug class in GoBench,
JaConTeBe, DataRaceBench or a published Jepsen analysis. None of the benchmark code or
tests is included; the real corpora are Go, Java and C/OpenMP and were not available here.
The checker cases give the engine a hand-written model, so they measure the checker and not
the LLM step that writes models. This guards the deterministic engines against regressions.
It says nothing about recall on real code.
