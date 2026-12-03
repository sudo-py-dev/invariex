# Recall benchmark

Small Python cases, each with `pre.py` (the bug) and `fixed.py` (the same code fixed).
`python -m invariex.recallbench` prints found/missed per case and exits 1 if recall drops
below `baseline.json` or any fixed variant is flagged. `tests/test_recall_benchmark.py` runs
it in CI.

## What is real and what is not

All cases are original code written from the description of a bug class in GoBench,
JaConTeBe, DataRaceBench or a published Jepsen analysis. None of the benchmark code or
tests is included; the real corpora are Go, Java and C/OpenMP and were not available here.
The checker cases give the engine a hand-written model, so they measure the checker and not
the LLM step that writes models. This guards the deterministic engines against regressions.
It says nothing about recall on real code.

## Known gaps

`known_gaps` in the manifest lists bug shapes an engine is expected to miss or falsely
flag today, each with its current outcome asserted, so CI notices when the engine moves
in either direction. When an engine starts catching a gap case, promote the case to the
recall set in the same PR.

- `drb_unguarded_flag` (lockdiscipline, expected: missed, deliberate): a flag written
  under a lock and polled bare. It is a data race in the C/OpenMP original, not in
  Python, where the bare read is one atomic load of the current value; locking the
  getter would change nothing for its caller. Bare reads are reported only when they
  decide a branch in the same method.

- `py_cross_function_async` (asynccheck, expected: missed): check-then-act over an await
  with the write in a helper. `analyze_python` reads one function at a time, so the check
  in `get()` and the write in `_render()` are never connected.
