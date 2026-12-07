#!/usr/bin/env python3
"""Bump the package version in its single source of truth, invariex/__init__.py.

Usage: python3 scripts/bump_version.py 0.3.0   (or: patch | minor | major)

Refuses to keep the current version, so a release cannot go out unbumped.
After bumping: commit, then `git tag v<version>` and push the tag; the release
workflow verifies the tag matches __version__ before publishing.
"""

import re
import sys
from pathlib import Path

INIT = Path(__file__).resolve().parent.parent / "invariex" / "__init__.py"
PEP440 = re.compile(r"^\d+\.\d+\.\d+(?:(a|b|rc)\d+)?(?:\.post\d+)?(?:\.dev\d+)?$")


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    current = re.search(r'__version__ = "([^"]+)"', INIT.read_text(encoding="utf-8")).group(1)
    arg = sys.argv[1]
    if arg in ("patch", "minor", "major"):
        base = current.split("-")[0]
        m = re.match(r"^(\d+)\.(\d+)\.(\d+)", base)
        if not m:
            print(f"cannot {arg}-bump non-numeric version {current!r}; pass an explicit version")
            return 2
        major, minor, patch = (int(x) for x in m.groups())
        new = {
            "patch": f"{major}.{minor}.{patch + 1}",
            "minor": f"{major}.{minor + 1}.0",
            "major": f"{major + 1}.0.0",
        }[arg]
    else:
        new = arg
    if not PEP440.match(new):
        print(f"{new!r} is not a PEP 440 release version (e.g. 0.3.0, 0.3.0rc1)")
        return 2
    if new == current:
        print(f"version is already {new}; a release needs a bump")
        return 1
    INIT.write_text(
        INIT.read_text(encoding="utf-8").replace(
            f'__version__ = "{current}"', f'__version__ = "{new}"', 1
        ),
        encoding="utf-8",
    )
    print(f"{current} -> {new}")
    print(f"next: git commit -am 'Bump version to {new}'")
    print(f"then: git tag v{new} && git push origin main v{new}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
