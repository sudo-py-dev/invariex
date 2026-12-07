"""Report generation.

Only *proven* findings are written. Every finding carries its bound and points
at its reproduction test, so a reader can rerun the proof.
"""

from __future__ import annotations

from pathlib import Path

from ..models import Job
from .codehawk import to_codehawk
from .markdown import to_markdown
from .sarif import to_sarif


def write_reports(job: Job, out_dir: str | Path) -> dict[str, str]:
    import json

    from ..home import make_private_dir, write_private

    # Reports describe bugs that may not be fixed yet: owner-only folder and files.
    out = make_private_dir(Path(out_dir))
    sarif_path = out / "invariex.sarif"
    md_path = out / "invariex-report.md"
    hawk_path = out / "invariex-codehawk.json"
    write_private(sarif_path, json.dumps(to_sarif(job), indent=2))
    write_private(md_path, to_markdown(job))
    write_private(hawk_path, json.dumps(to_codehawk(job), indent=2))
    return {"sarif": str(sarif_path), "markdown": str(md_path), "codehawk": str(hawk_path)}


__all__ = ["to_codehawk", "to_markdown", "to_sarif", "write_reports"]
