"""SARIF 2.1.0 output for GitHub code scanning."""

from __future__ import annotations

import hashlib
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


def _fingerprint(f) -> str:
    """Stable across runs so code scanning can track the same bug."""
    raw = "|".join([f.impact.value, f.source_file or f.target, f.schedule or f.description])
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _code_flows(f) -> dict[str, Any]:
    """The violating interleaving as a SARIF code flow, one location per step."""
    if not f.trace:
        return {}
    uri = f.source_file or f.target
    steps = []
    for s in f.trace:
        who = f"thread {s['thread']}" if s.get("kind") != "fault" else "environment"
        steps.append(
            {
                "location": {
                    "message": {"text": f"{who}: {s['op']}"},
                    "physicalLocation": {
                        "artifactLocation": {"uri": uri},
                        "region": {"startLine": max(1, f.source_line)},
                    },
                }
            }
        )
    return {"codeFlows": [{"threadFlows": [{"locations": steps}]}]}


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
                "fullDescription": {
                    "text": "A bounded model check found an interleaving violating an invariant, "
                    "and a reproduction test fails on the unmodified code."
                },
                "helpUri": _HOMEPAGE,
                "properties": {"tags": ["concurrency", "reliability"]},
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
                "partialFingerprints": {"invariex/v1": _fingerprint(f)},
                **_code_flows(f),
                "properties": {
                    "model_validation": (f.model_validation or {}).get("status", "unvalidated"),
                    "fix_verification": (f.fix_verification or {}).get("status", "none"),
                    "repro_command": f.repro_command,
                    "schedule": f.schedule,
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
                "invocations": [{"executionSuccessful": job.status == "done"}],
                "results": results,
            }
        ],
    }
