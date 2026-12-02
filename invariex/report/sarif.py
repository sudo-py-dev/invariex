"""SARIF 2.1.0 output for GitHub code scanning."""

from __future__ import annotations

from typing import Any

from .. import __version__
from ..models import Job, Severity

_SARIF_LEVEL = {
    Severity.CRITICAL: "error",
    Severity.HIGH: "error",
    Severity.MEDIUM: "warning",
    Severity.LOW: "note",
}

_HOMEPAGE = "https://github.com/sudo-py-dev/invariex"


def to_sarif(job: Job) -> dict[str, Any]:
    results = []
    rule_ids: dict[str, dict[str, Any]] = {}
    for f in job.findings:
        rule_id = f"invariex/{f.impact.value}"
        rule_ids.setdefault(
            rule_id,
            {
                "id": rule_id,
                "name": f.impact.value,
                "shortDescription": {"text": f"Concurrency bug: {f.impact.value}"},
            },
        )
        results.append(
            {
                "ruleId": rule_id,
                "level": _SARIF_LEVEL[f.severity],
                "message": {
                    "text": f"{f.description} (bound: {f.bound}; repro: {f.repro_test_path})"
                },
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": f.source_file or f.target},
                            "region": {"startLine": max(1, f.source_line)},
                        }
                    }
                ],
                "properties": {
                    "severity": f.severity.value,
                    "bound": f.bound,
                    "repro_test": f.repro_test_path,
                    "patch": f.patch_path,
                },
            }
        )
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "invariex",
                        "informationUri": _HOMEPAGE,
                        "version": __version__,
                        "rules": list(rule_ids.values()),
                    }
                },
                "results": results,
            }
        ],
    }
