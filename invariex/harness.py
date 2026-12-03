"""Repro harness scaffolds: turn a counterexample schedule into a real test skeleton.

The prove-it gate needs a test that fails on the real code. Writing one by hand per
language is where agents waste revisions, so this module renders idiomatic skeletons:

* **python / javascript / go**: a *turnstile* that forces the exact interleaving from
  the model's counterexample, so the test is deterministic;
* **rust**: a Shuttle (random + PCT, scales) or Loom (exhaustive, small) test that
  explores schedules around the same threads.

Every scaffold ends in a placeholder that FAILS with the marker below. The agent must
replace each TODO with real calls into the code under test and a real assertion of
the invariant. The prove-it gate rejects any run whose output still contains the
marker, so an unfinished scaffold can never count as a reproduction.
"""

from __future__ import annotations

import re
import shlex
import sys
from dataclasses import dataclass
from typing import Any

PLACEHOLDER_MARKER = "INVARIEX_SCAFFOLD_TODO"

SUPPORTED = ("python", "javascript", "go", "rust-shuttle", "rust-loom")

# Repro commands run the interpreter invariex itself runs on: bare `python` is not
# guaranteed to exist (many Linux boxes ship only python3).
PY = shlex.quote(sys.executable)
_ALIASES = {
    "js": "javascript",
    "node": "javascript",
    "typescript": "javascript",
    "ts": "javascript",
    "py": "python",
    "rust": "rust-shuttle",
    "shuttle": "rust-shuttle",
    "loom": "rust-loom",
    "golang": "go",
}


@dataclass
class Scaffold:
    language: str
    path: str
    command: str
    source: str
    notes: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "language": self.language,
            "path": self.path,
            "command": self.command,
            "source": self.source,
            "notes": self.notes,
        }


def _ident(name: str) -> str:
    s = re.sub(r"[^0-9a-zA-Z]+", "_", name).strip("_").lower() or "repro"
    return s if not s[0].isdigit() else f"t_{s}"


def _steps(trace: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"thread": s.get("thread", 0), "op": str(s.get("op", "step")), "kind": s.get("kind", "op")}
        for s in trace
    ]


def _label(s: dict[str, Any]) -> str:
    return f"thread {s['thread']}" if s["kind"] == "op" else str(s["kind"])


def _schedule_comment(steps: list[dict[str, Any]], prefix: str) -> str:
    lines = [f"{prefix} Counterexample schedule from the model (one step per line):"]
    for i, s in enumerate(steps):
        if s["kind"] == "deadlock":
            lines.append(f"{prefix}   {i}. DEADLOCK: no thread can move")
            continue
        if s["kind"] == "cycle":
            lines.append(f"{prefix}   {i}. --- the steps below repeat forever ---")
            continue
        if s["kind"] == "livelock":
            lines.append(f"{prefix}   {i}. LIVELOCK: back to the start of the cycle")
            continue
        who = f"thread {s['thread']}" if s["kind"] == "op" else f"environment ({s['kind']})"
        lines.append(f"{prefix}   {i}. {who}: {s['op']}")
    return "\n".join(lines)


def render(language: str, name: str, trace: list[dict[str, Any]]) -> Scaffold:
    """Render a scaffold for ``language`` from a counterexample ``trace``."""
    lang = _ALIASES.get(language.lower(), language.lower())
    if lang not in SUPPORTED:
        raise ValueError(f"no harness for {language!r}; supported: {', '.join(SUPPORTED)}")
    ident = _ident(name)
    steps = _steps(trace)
    return _RENDERERS[lang](ident, steps)


def _python(ident: str, steps: list[dict[str, Any]]) -> Scaffold:
    body = []
    for i, s in enumerate(steps):
        body.append(
            f"    # step {i}: {s['op']} ({_label(s)})\n"
            f"    def s{i}():\n"
            f"        pass  # TODO: call the code under test for '{s['op']}'\n"
        )
    run = ",\n        ".join(f"({s['thread']}, s{i})" for i, s in enumerate(steps))
    src = f'''"""Reproduction: forces the counterexample interleaving, deterministically."""

import threading

{_schedule_comment(steps, "#")}


class Turnstile:
    """Runs step i only after steps 0..i-1 have finished, whichever thread owns it."""

    def __init__(self):
        self.cv = threading.Condition()
        self.turn = 0
        self.errors = []

    def run(self, plan):
        threads = {{}}
        for idx, (tid, fn) in enumerate(plan):
            threads.setdefault(tid, []).append((idx, fn))

        def worker(items):
            for idx, fn in items:
                with self.cv:
                    self.cv.wait_for(lambda: self.turn == idx, timeout=10)
                    try:
                        fn()
                    except BaseException as e:  # surface failures from any thread
                        self.errors.append(e)
                    self.turn += 1
                    self.cv.notify_all()

        ts = [threading.Thread(target=worker, args=(v,)) for v in threads.values()]
        for t in ts:
            t.start()
        for t in ts:
            t.join(timeout=20)
        if self.errors:
            raise self.errors[0]


def test_{ident}():
{chr(10).join(body)}
    Turnstile().run([
        {run},
    ])
    # TODO: assert the invariant that the model says is violated.
    raise AssertionError("{PLACEHOLDER_MARKER}: replace the TODOs with real calls and an assertion")
'''
    return Scaffold(
        "python",
        f"tests/test_repro_{ident}.py",
        f"{PY} -m pytest -x -q tests/test_repro_{ident}.py",
        src,
        "Steps run strictly in schedule order. Hold each step's lock/IO inside its own function.",
    )


def _javascript(ident: str, steps: list[dict[str, Any]]) -> Scaffold:
    body = []
    for i, s in enumerate(steps):
        body.append(
            f"  // step {i}: {s['op']} ({_label(s)})\n"
            f"  const s{i} = async () => {{\n"
            f"    // TODO: call the code under test for '{s['op']}'\n  }};"
        )
    plan = ", ".join(f"[{s['thread']}, s{i}]" for i, s in enumerate(steps))
    src = f"""// Reproduction: forces the counterexample interleaving of async tasks.
import test from 'node:test';
import assert from 'node:assert/strict';

{_schedule_comment(steps, "//")}

// Runs step i only after steps 0..i-1 resolved, whichever "thread" (task) owns it.
async function turnstile(plan) {{
  let turn = 0;
  const waiters = new Map();
  const wait = (i) => (turn === i ? Promise.resolve() : new Promise((r) => waiters.set(i, r)));
  const advance = () => {{ turn += 1; waiters.get(turn)?.(); }};
  const owners = new Map();
  plan.forEach(([tid, fn], i) => owners.set(tid, [...(owners.get(tid) ?? []), [i, fn]]));
  await Promise.all([...owners.values()].map(async (items) => {{
    for (const [i, fn] of items) {{
      await wait(i);
      try {{ await fn(); }} finally {{ advance(); }}
    }}
  }}));
}}

test('{ident}', async () => {{
{chr(10).join(body)}
  await turnstile([{plan}]);
  // TODO: assert the invariant that the model says is violated.
  assert.fail('{PLACEHOLDER_MARKER}: replace the TODOs with real calls and an assertion');
}});
"""
    return Scaffold(
        "javascript",
        f"test/repro_{ident}.test.mjs",
        f"node test/repro_{ident}.test.mjs",
        src,
        "Needs Node 18+. For TypeScript, compile first or run via tsx and adjust the command.",
    )


def _go(ident: str, steps: list[dict[str, Any]]) -> Scaffold:
    fn = "".join(w.capitalize() for w in ident.split("_"))
    body = []
    for i, s in enumerate(steps):
        body.append(
            f"\t// step {i}: {s['op']} ({_label(s)})\n"
            f"\ts{i} := func() {{\n\t\t// TODO: call the code under test for '{s['op']}'\n\t}}"
        )
    plan = ", ".join(
        f"{{{s['thread'] if s['thread'] >= 0 else 0}, s{i}}}" for i, s in enumerate(steps)
    )
    src = f"""package repro

import (
\t"sync"
\t"testing"
)

{_schedule_comment(steps, "//")}

type step struct {{
\tthread int
\tfn     func()
}}

// turnstile runs step i only after steps 0..i-1 finished, on the goroutine of its thread.
func turnstile(plan []step) {{
\tdone := make([]chan struct{{}}, len(plan)+1)
\tfor i := range done {{
\t\tdone[i] = make(chan struct{{}})
\t}}
\tclose(done[0])
\tvar wg sync.WaitGroup
\tbyThread := map[int][]int{{}}
\tfor i, s := range plan {{
\t\tbyThread[s.thread] = append(byThread[s.thread], i)
\t}}
\tfor _, idxs := range byThread {{
\t\twg.Add(1)
\t\tgo func(idxs []int) {{
\t\t\tdefer wg.Done()
\t\t\tfor _, i := range idxs {{
\t\t\t\t<-done[i]
\t\t\t\tplan[i].fn()
\t\t\t\tclose(done[i+1])
\t\t\t}}
\t\t}}(idxs)
\t}}
\twg.Wait()
}}

func TestRepro{fn}(t *testing.T) {{
{chr(10).join(body)}
\tturnstile([]step{{{plan}}})
\t// TODO: assert the invariant that the model says is violated.
\tt.Fatal("{PLACEHOLDER_MARKER}: replace the TODOs with real calls and an assertion")
}}
"""
    return Scaffold(
        "go",
        f"repro_{ident}_test.go",
        f"go test -race -count=1 -run TestRepro{fn} ./...",
        src,
        "-race also reports unsynchronised access the schedule exposes. Move the file into the "
        "package under test if it needs unexported names.",
    )


def _rust(kind: str):
    def render_rust(ident: str, steps: list[dict[str, Any]]) -> Scaffold:
        threads = sorted({s["thread"] for s in steps if s["kind"] == "op"}) or [0]
        spawns = "\n".join(
            f"        let h{t} = thread::spawn(move || {{\n"
            f"            // TODO: thread {t} ops, in order: "
            f"{', '.join(s['op'] for s in steps if s['thread'] == t) or '(none)'}\n"
            f"        }});"
            for t in threads
        )
        joins = "\n".join(f"        h{t}.join().unwrap();" for t in threads)
        if kind == "loom":
            head = "use loom::thread;"
            runner = "loom::model(|| {"
            close = "    });"
            cmd = f"env RUSTFLAGS=--cfg=loom cargo test --test repro_{ident} --release"
            note = (
                "Loom explores every interleaving, so keep it small (2 threads, few ops). Needs "
                "`loom` as a dev-dependency under cfg(loom), and loom::sync types in the code "
                "under test."
            )
        else:
            head = "use shuttle::thread;"
            runner = "shuttle::check_pct(|| {"
            close = "    }, 10_000, 3);"
            cmd = f"cargo test --test repro_{ident}"
            note = (
                "Shuttle samples schedules (PCT, depth 3) and scales to larger tests; a failure "
                "prints a replayable schedule. Needs `shuttle` as a dev-dependency and "
                "shuttle::sync types."
            )
        src = f"""//! Reproduction ({kind}): explores schedules around the counterexample's threads.
{head}

{_schedule_comment(steps, "//")}

#[test]
fn repro_{ident}() {{
    {runner}
{spawns}
{joins}
        // TODO: assert the invariant that the model says is violated.
        panic!("{PLACEHOLDER_MARKER}: replace the TODOs with real calls and an assertion");
{close}
}}
"""
        return Scaffold(f"rust-{kind}", f"tests/repro_{ident}.rs", cmd, src, note)

    return render_rust


_RENDERERS = {
    "python": _python,
    "javascript": _javascript,
    "go": _go,
    "rust-shuttle": _rust("shuttle"),
    "rust-loom": _rust("loom"),
}
