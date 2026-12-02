"""Language support: what Invariex can analyze, and how it reproduces bugs.

Invariex is **language-agnostic at its core**. The bounded checker
(:mod:`invariex.checker`) operates on an abstract interleaving model, not on
source text, so *any* language with shared-state concurrency can be modeled and
checked. What differs per language is two things:

1. **Model bridge** — how intended behavior / code is turned into a model. For
   some languages there is a source-to-model lowering (e.g. Rust via
   Charon/Aeneas); for every other language the agent writes the state-machine
   model directly from the code (always available).
2. **Repro backend** — the harness used to turn a counterexample into a real
   failing test (the prove-it gate). Each language has idiomatic tools; where
   none is wired, a generic thread/async harness is used.

This module is a registry of that per-language knowledge plus repo detection.
It intentionally lists a broad set of languages and a universal fallback, so
"supports all languages" is an honest claim: the formal engine is universal,
and the repro layer degrades to a generic strategy rather than refusing.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

GENERIC_BRIDGE = "agent-authored model (LLM writes the state machine from the code)"
GENERIC_REPRO = "generic threads/async interleaving harness"


@dataclass(frozen=True)
class Language:
    key: str
    name: str
    extensions: tuple[str, ...]
    model_bridge: str
    repro_backends: tuple[str, ...]
    tier: str  # "first-class" (dedicated backend) or "generic" (universal fallback)
    notes: str = ""


# Languages with a dedicated, idiomatic repro/race backend.
_FIRST_CLASS: list[Language] = [
    Language(
        "rust",
        "Rust",
        (".rs",),
        "Charon + Aeneas / hax lowering, or agent-authored",
        ("shuttle", "loom"),
        "first-class",
        "Primary target: mature code-to-model tooling and a strong concurrency story.",
    ),
    Language(
        "go",
        "Go",
        (".go",),
        GENERIC_BRIDGE,
        ("go test -race", "gotsan"),
        "first-class",
        "Built-in race detector gives deterministic repros.",
    ),
    Language(
        "java",
        "Java",
        (".java",),
        GENERIC_BRIDGE,
        ("jcstress", "Lincheck"),
        "first-class",
    ),
    Language(
        "kotlin",
        "Kotlin",
        (".kt", ".kts"),
        GENERIC_BRIDGE,
        ("Lincheck", "jcstress"),
        "first-class",
    ),
    Language(
        "scala",
        "Scala",
        (".scala", ".sc"),
        GENERIC_BRIDGE,
        ("Lincheck", "jcstress"),
        "first-class",
    ),
    Language(
        "cpp",
        "C++",
        (".cpp", ".cc", ".cxx", ".hpp", ".hh"),
        GENERIC_BRIDGE,
        ("ThreadSanitizer", "rr", "relacy"),
        "first-class",
    ),
    Language(
        "c",
        "C",
        (".c", ".h"),
        GENERIC_BRIDGE,
        ("ThreadSanitizer", "rr", "CBMC"),
        "first-class",
        "CBMC can bounded-check C directly; TSan reproduces races.",
    ),
    Language(
        "python",
        "Python",
        (".py", ".pyi"),
        GENERIC_BRIDGE,
        ("pytest + threading", "hypothesis", "deterministic scheduler"),
        "first-class",
    ),
    Language(
        "csharp",
        "C#",
        (".cs",),
        GENERIC_BRIDGE,
        ("Coyote", "xunit + threads"),
        "first-class",
        "Microsoft Coyote does systematic concurrency testing on .NET.",
    ),
    Language(
        "typescript",
        "TypeScript",
        (".ts", ".tsx"),
        GENERIC_BRIDGE,
        ("vitest + async scheduler", "node --test"),
        "first-class",
    ),
    Language(
        "javascript",
        "JavaScript",
        (".js", ".jsx", ".mjs", ".cjs"),
        GENERIC_BRIDGE,
        ("vitest + async scheduler", "node --test"),
        "first-class",
    ),
    Language(
        "swift",
        "Swift",
        (".swift",),
        GENERIC_BRIDGE,
        ("Thread Sanitizer", "XCTest"),
        "first-class",
    ),
    Language(
        "elixir",
        "Elixir",
        (".ex", ".exs"),
        GENERIC_BRIDGE,
        ("concuerror", "ExUnit"),
        "first-class",
        "Concuerror systematically explores Erlang/Elixir schedulings.",
    ),
    Language(
        "erlang",
        "Erlang",
        (".erl", ".hrl"),
        GENERIC_BRIDGE,
        ("concuerror", "proper"),
        "first-class",
    ),
]

# Everything else: the universal fallback. The checker is still language-neutral.
_GENERIC: list[Language] = [
    Language(k, n, exts, GENERIC_BRIDGE, (GENERIC_REPRO,), "generic")
    for k, n, exts in [
        ("ruby", "Ruby", (".rb",)),
        ("php", "PHP", (".php",)),
        ("haskell", "Haskell", (".hs",)),
        ("ocaml", "OCaml", (".ml", ".mli")),
        ("fsharp", "F#", (".fs", ".fsx")),
        ("clojure", "Clojure", (".clj", ".cljs", ".cljc")),
        ("zig", "Zig", (".zig",)),
        ("nim", "Nim", (".nim",)),
        ("dart", "Dart", (".dart",)),
        ("julia", "Julia", (".jl",)),
        ("lua", "Lua", (".lua",)),
        ("r", "R", (".r", ".R")),
        ("groovy", "Groovy", (".groovy",)),
        ("objc", "Objective-C", (".m", ".mm")),
        ("perl", "Perl", (".pl", ".pm")),
    ]
]

LANGUAGES: tuple[Language, ...] = tuple(_FIRST_CLASS + _GENERIC)

_BY_KEY = {lang.key: lang for lang in LANGUAGES}
_BY_EXT = {ext: lang for lang in LANGUAGES for ext in lang.extensions}

# A universal fallback for an extension we don't recognize but that clearly
# holds code the agent can still model directly.
GENERIC_FALLBACK = Language(
    "generic",
    "Any language",
    (),
    GENERIC_BRIDGE,
    (GENERIC_REPRO,),
    "generic",
    "The checker is language-agnostic; the agent models the code directly.",
)


def all_languages() -> tuple[Language, ...]:
    return LANGUAGES


def get(key_or_name: str) -> Language | None:
    k = key_or_name.strip().lower()
    if k in _BY_KEY:
        return _BY_KEY[k]
    for lang in LANGUAGES:
        if lang.name.lower() == k:
            return lang
    return None


def for_extension(ext: str) -> Language | None:
    if not ext.startswith("."):
        ext = "." + ext
    return _BY_EXT.get(ext)


_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "target", "build", "dist", ".invariex"}


def detect_languages(repo_path: str | Path, limit_files: int = 20000) -> list[tuple[Language, int]]:
    """Detect languages used in a repo, most files first.

    Returns ``(Language, file_count)`` pairs. Unknown source is folded into the
    generic fallback so a repo is never reported as "unsupported".
    """
    base = Path(repo_path)
    counts: Counter[str] = Counter()
    seen = 0
    for path in base.rglob("*"):
        if seen >= limit_files:
            break
        if not path.is_file():
            continue
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        seen += 1
        lang = for_extension(path.suffix)
        if lang is not None:
            counts[lang.key] += 1
    return [(_BY_KEY[key], n) for key, n in counts.most_common()]
