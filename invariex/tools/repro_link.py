"""Does a reproduction exercise the repo, and does it fail for a real reason?

The gate used to accept any command that exited non-zero three times the same way:
`sh -c "exit 1"` passed. Two checks close that, both used by `verify_repro(strict=True)`:

- `failure_problem`: a failure that is a compile or syntax error, a collection error, or
  a bare non-zero exit with no failure message says nothing about the code under test.
- `link_to_repo`: the test must import, or name by path, another file of the repo. A
  Python test is read with `ast`. Tests in other languages cannot be read here, so they
  are reported as unchecked, never as linked.

Neither check proves the bug is real. A test can import the repo and still fail for a
reason unrelated to the claimed bug; `verify_fix` (the fix flips fail to pass) is what
shows the test is about the code.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

# Failures that mean "the test did not run", whatever the code under test does.
_NOT_A_TEST_RESULT = re.compile(
    r"SyntaxError|IndentationError|TabError|ERROR collecting|errors? during collection|"
    r"collected 0 items|no tests ran|error: could not compile|error\[E\d+\]|"
    r"cannot find symbol|error TS\d+|ImportError|ModuleNotFoundError",
)
_FAILURE_WORD = re.compile(r"assert|error|fail|panic|exception|traceback|expected|mismatch", re.I)

_INLINE_PROGRAMS = frozenset(
    {"sh", "bash", "dash", "zsh", "ksh", "cmd", "cmd.exe", "powershell", "pwsh", "env", "false"}
)
_INLINE_FLAGS = {"-c": "python", "-e": "node", "--eval": "node"}
# Runners that find their tests inside the repo, so no file argument is needed.
_SUITE_RUNNERS = frozenset(
    {"pytest", "py.test", "tox", "nox", "go", "cargo", "npm", "yarn", "pnpm", "mvn", "mvnw",
     "gradle", "gradlew", "make", "ctest", "dotnet", "rspec", "bundle", "mix", "swift"}
)  # fmt: skip
_CODE_SUFFIXES = {".js", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rs", ".java", ".kt", ".cs",
                  ".rb", ".c", ".cc", ".cpp", ".php", ".swift", ".ex", ".exs"}  # fmt: skip


def failure_problem(output: str) -> str:
    """Why a non-zero run is not a test failure, or '' when it looks like one."""
    if m := _NOT_A_TEST_RESULT.search(output):
        return f"the run failed with '{m.group(0)}', which is not a test result"
    if not _FAILURE_WORD.search(output):
        return "the run exited non-zero without any failure message"
    return ""


def _prog(argv: list[str]) -> str:
    return Path(argv[0]).name.lower() if argv else ""


def _is_inline(argv: list[str]) -> bool:
    name = _prog(argv)
    if name in _INLINE_PROGRAMS:
        return True
    if name.startswith(("python", "node", "ruby", "perl", "php")):
        return any(a in _INLINE_FLAGS or a == "-e" for a in argv[1:3])
    return False


def _repo_file(root: Path, token: str, base: Path | None = None) -> Path | None:
    """The repo file a command-line token names (a `::test` suffix is dropped)."""
    path = token.split("::", 1)[0]
    if not path or path.startswith("-"):
        return None
    for start in (root, base) if base else (root,):
        try:
            cand = (start / path).resolve()
            cand.relative_to(root.resolve())
        except (OSError, ValueError):
            continue
        if cand.is_file():
            return cand
    return None


def _module_file(root: Path, here: Path, module: str, level: int) -> Path | None:
    """A repo file that `module` (as imported by `here`) names, if there is one."""
    parts = [p for p in module.split(".") if p]
    bases = [here.parent] if level else [root, root / "src", here.parent]
    if level > 1:
        bases = [here.parent.parents[level - 2]] if len(here.parent.parents) >= level - 1 else []
    for base in bases:
        for cut in range(len(parts), 0, -1):
            stem = base.joinpath(*parts[:cut])
            for cand in (stem.with_suffix(".py"), stem / "__init__.py"):
                if cand.is_file() and cand.resolve() != here.resolve():
                    return cand
        if level and not parts and (base / "__init__.py").is_file():
            return base / "__init__.py"
    return None


def _python_links(root: Path, test: Path) -> bool:
    try:
        tree = ast.parse(test.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError, ValueError):
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods = [(a.name, 0) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            mods = [(node.module or "", node.level)]
            mods += [(f"{node.module or ''}.{a.name}".strip("."), node.level) for a in node.names]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            s = node.value
            if (
                0 < len(s) < 260
                and "\n" not in s
                and (f := _repo_file(root, s, test.parent))
                and f.resolve() != test.resolve()
            ):
                return True
            continue
        else:
            continue
        if any(_module_file(root, test, m, lvl) for m, lvl in mods):
            return True
    return False


def link_to_repo(workdir: str, argv: list[str], test_path: str = "") -> tuple[bool | None, str]:
    """(linked, why). True: the test uses repo code. False: it does not. None: unchecked."""
    root = Path(workdir)
    tests: list[Path] = []
    if test_path and (f := _repo_file(root, test_path)):
        tests.append(f)
    for tok in argv[1:]:
        if (f := _repo_file(root, tok)) and f not in tests:
            tests.append(f)
    py = [t for t in tests if t.suffix == ".py"]
    if py:
        if any(_python_links(root, t) for t in py):
            return True, "the test imports or names repo code"
        names = ", ".join(t.name for t in py[:3])
        return False, f"{names} does not import or name any other file of the repo"
    if any(t.suffix in _CODE_SUFFIXES for t in tests):
        return None, "test language is not Python: use of repo code not checked"
    if _is_inline(argv):
        return False, "an inline command is not a reproduction test (it names no repo test file)"
    if _prog(argv) in _SUITE_RUNNERS:
        return None, "runs the repo's own test suite: use of repo code not checked"
    return False, "the command names no test file inside the repo"
