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

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    sarif_path = out / "invariex.sarif"
    md_path = out / "invariex-report.md"
    hawk_path = out / "invariex-codehawk.json"
    sarif_path.write_text(json.dumps(to_sarif(job), indent=2), encoding="utf-8")
    md_path.write_text(to_markdown(job), encoding="utf-8")
    hawk_path.write_text(json.dumps(to_codehawk(job), indent=2), encoding="utf-8")
    return {"sarif": str(sarif_path), "markdown": str(md_path), "codehawk": str(hawk_path)}


__all__ = ["to_codehawk", "to_markdown", "to_sarif", "write_reports"]
