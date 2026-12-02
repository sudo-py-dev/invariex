"""Variant analysis: after a proven finding, find other copies of the same code pattern.

From the vulnerable snippet of a proven finding this builds a pattern, scans the repo
and returns each other match as a lead. Two engines:

- Semgrep, when installed: a rule is generated (identifiers become metavariables) and run.
- A regex fallback otherwise: every non-keyword variable becomes a wildcard that must
  match the same name wherever it repeats; called names (``os.path.exists(``), keywords,
  punctuation and string-literal positions stay as written; up to three unrelated lines
  may sit between consecutive snippet lines.

The pattern is checked against the original snippet first: if it does not match where the
finding was proven, the result is INCONCLUSIVE, never an empty pass. A match is a lead
(same shape of code), not a finding: it still needs its own failing test.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

KEYWORDS = frozenset(
    """if else elif for while return not and or in is None True False null true false
    def fn func function let var const class self this with as try except catch finally
    raise throw await async yield import from lock unlock await go defer match case new
    delete mut pub impl use struct enum type void int char long""".split()
)
SKIP_DIRS = frozenset(
    {".git", "node_modules", ".venv", "venv", "vendor", "__pycache__", "target", "dist", "build"}
)
CODE_EXTS = frozenset(
    ".py .js .ts .tsx .jsx .go .rs .java .kt .c .cc .cpp .h .hpp .rb .php .cs .swift".split()
)
MAX_FILE_BYTES = 1_000_000
MAX_MATCHES = 50
GAP_LINES = 3

_TOKEN = re.compile(
    r"(?P<str>\"[^\"\n]*\"|'[^'\n]*')|(?P<call>[A-Za-z_][\w.]*)(?=\s*\()"
    r"|(?P<id>[A-Za-z_][\w.]*)|(?P<num>\d+(?:\.\d+)?)|(?P<ws>\s+)|(?P<other>.)"
)


class VariantError(ValueError):
    """The request cannot be turned into a usable pattern."""


def _clean_lines(snippet: str) -> list[str]:
    lines = [ln.strip() for ln in snippet.splitlines()]
    lines = [ln for ln in lines if ln and not ln.startswith(("#", "//"))]
    if not lines:
        raise VariantError("snippet is empty")
    if len(lines) > 12:
        raise VariantError("snippet too long: give the 1 to 12 lines that make the bug")
    return lines


def regex_from_snippet(snippet: str) -> str:
    """The regex fallback pattern for ``snippet`` (see module docstring)."""
    names: dict[str, str] = {}
    parts: list[str] = []
    for line in _clean_lines(snippet):
        out: list[str] = []
        for m in _TOKEN.finditer(line):
            kind, text = m.lastgroup, m.group()
            if kind == "str":
                out.append(r"(?:\"[^\"\n]*\"|'[^'\n]*')")
            elif kind == "call" or (kind == "id" and text in KEYWORDS):
                out.append(re.escape(text))
            elif kind == "id":
                if text not in names:
                    names[text] = f"v{len(names)}"
                    out.append(f"(?P<{names[text]}>[\\w.]+)")
                else:
                    out.append(f"(?P={names[text]})")
            elif kind == "num":
                out.append(r"\d+(?:\.\d+)?")
            elif kind == "ws":
                out.append(r"\s*")
            else:
                out.append(re.escape(text))
        parts.append("".join(out))
    joiner = rf"\n(?:[^\n]*\n){{0,{GAP_LINES}}}?[^\n]*?"
    return r"[ \t]*" + joiner.join(parts)


def semgrep_rule(snippet: str, language: str, rule_id: str = "invariex-variant") -> str:
    """A Semgrep rule (YAML text) for ``snippet``: variables become metavariables."""
    import textwrap

    _clean_lines(snippet)  # validates
    kept = [ln for ln in textwrap.dedent(snippet).splitlines() if ln.strip()]
    kept = [ln for ln in kept if not ln.strip().startswith(("#", "//"))]
    names: dict[str, str] = {}
    lines = []
    for raw in kept:
        indent = raw[: len(raw) - len(raw.lstrip())]
        line = raw.strip()
        out = [indent]
        for m in _TOKEN.finditer(line):
            kind, text = m.lastgroup, m.group()
            if kind == "str":
                out.append('"..."')
            elif kind == "id" and text not in KEYWORDS:
                names.setdefault(text, f"$V{len(names) + 1}")
                out.append(names[text])
            else:
                out.append(text)
        lines.append("".join(out))
    pattern = "\n".join(f"      {ln}" for ln in lines)
    return (
        "rules:\n"
        f"  - id: {rule_id}\n"
        "    languages: [" + language + "]\n"
        "    severity: WARNING\n"
        '    message: "same pattern as a proven invariex finding"\n'
        "    pattern: |\n" + pattern + "\n"
    )


_LANG = {
    ".py": "python", ".js": "javascript", ".jsx": "javascript", ".ts": "typescript",
    ".tsx": "typescript", ".go": "go", ".rs": "rust", ".java": "java", ".c": "c",
    ".cc": "cpp", ".cpp": "cpp", ".rb": "ruby", ".php": "php", ".cs": "csharp",
}  # fmt: skip


def language_of(path: str) -> str:
    return _LANG.get(Path(path).suffix.lower(), "generic")


@dataclass
class Variant:
    file: str
    line: int
    snippet: str
    via: str = "regex"

    def to_dict(self) -> dict[str, Any]:
        return {"file": self.file, "line": self.line, "snippet": self.snippet, "via": self.via}


def _files(repo: Path, exts: set[str]):
    for p in sorted(repo.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in exts:
            continue
        rel = p.relative_to(repo)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        try:
            if p.stat().st_size > MAX_FILE_BYTES:
                continue
        except OSError:
            continue
        yield p, rel


def scan_regex(
    repo: str, snippet: str, origin_file: str, origin_line: int
) -> tuple[list[Variant], dict[str, Any]]:
    """Scan ``repo`` with the regex pattern. Raises VariantError if it misses the original."""
    root = Path(repo).resolve()
    pattern = regex_from_snippet(snippet)
    try:
        rx = re.compile(pattern, re.MULTILINE)
    except re.error as e:
        raise VariantError(f"could not build a pattern from the snippet: {e}") from e
    origin = (root / origin_file).resolve()
    try:
        origin.relative_to(root)
        text = origin.read_text(encoding="utf-8", errors="replace")
    except (ValueError, OSError) as e:
        raise VariantError(f"cannot read {origin_file} inside the repo") from e
    own = [text.count("\n", 0, m.start()) + 1 for m in rx.finditer(text)]
    if not own:
        raise VariantError(
            "the derived pattern does not match the snippet in its own file, so a scan "
            "would prove nothing; give the exact lines from the file"
        )
    ext = origin.suffix.lower()
    exts = {ext} if ext in CODE_EXTS else set(CODE_EXTS)
    found: list[Variant] = []
    scanned = 0
    for p, rel in _files(root, exts):
        scanned += 1
        try:
            body = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in rx.finditer(body):
            line = body.count("\n", 0, m.start()) + 1
            if p.resolve() == origin and (not origin_line or abs(line - origin_line) <= 1):
                continue
            if p.resolve() == origin and not origin_line and line in own[:1]:
                continue
            first = m.group().strip().splitlines()[0][:200]
            found.append(Variant(str(rel), line, first))
            if len(found) >= MAX_MATCHES:
                break
        if len(found) >= MAX_MATCHES:
            break
    info = {"engine": "regex", "pattern": pattern, "files_scanned": scanned,
            "capped": len(found) >= MAX_MATCHES}  # fmt: skip
    return found, info


def parse_semgrep(output: str, origin_file: str, origin_line: int) -> list[Variant]:
    """Matches from ``semgrep --json`` output, minus the original location."""
    data = json.loads(output)
    out = []
    for r in data.get("results", []):
        path, line = r.get("path", ""), r.get("start", {}).get("line", 0)
        if path == origin_file and (not origin_line or abs(line - origin_line) <= 1):
            continue
        out.append(Variant(path, line, str(r.get("extra", {}).get("lines", "")).strip()[:200],
                           "semgrep"))  # fmt: skip
    return out[:MAX_MATCHES]
