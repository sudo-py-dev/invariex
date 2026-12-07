"""Variant analysis: a second copy of a proven TOCTOU is flagged, with honest limits."""

import sys

import pytest

from invariex.agent import InvestigationResult, ReproSpec
from invariex.agent.base import Lead
from invariex.orchestrator import Orchestrator
from invariex.tools import registry
from invariex.variants import (
    VariantError,
    parse_semgrep,
    regex_from_snippet,
    scan_regex,
    semgrep_rule,
)

SNIPPET = 'if not os.path.exists(path):\n    open(path, "w")'
A = (
    "import os\n\ndef make(path):\n"
    "    if not os.path.exists(path):\n"
    '        open(path, "w").write("x")\n'
)
B = (
    "import os\n\ndef other(target):\n"
    "    if not os.path.exists(target):\n"
    '        log("creating")\n'
    '        fh = open(target, "w")\n'
)
SAFE = "import os\n\ndef ok(p):\n    if os.path.exists(p):\n        return\n    open(p)\n"


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "a.py").write_text(A)
    (tmp_path / "b.py").write_text(B)
    (tmp_path / "c.py").write_text(SAFE)
    (tmp_path / "check.py").write_text("import c\nraise SystemExit('AssertionError: bug')\n")
    return tmp_path


def test_second_copy_is_flagged_and_origin_is_not(repo):
    found, info = scan_regex(str(repo), SNIPPET, "a.py", 4)
    assert [(v.file, v.line) for v in found] == [("b.py", 4)]
    assert info["engine"] == "regex" and info["files_scanned"] >= 3


def test_pattern_that_misses_its_origin_is_inconclusive_not_empty(repo):
    with pytest.raises(VariantError):
        scan_regex(str(repo), "if never_there(x):\n    boom(x)", "a.py", 4)
    res = registry["find_variants"](str(repo)).run(
        snippet="if never_there(x):\n    boom(x)", file="a.py", line=4
    )
    assert "INCONCLUSIVE" in res.content and res.data["verdict"] == "inconclusive"


def test_tool_reports_leads_with_bound(repo):
    res = registry["find_variants"](str(repo)).run(snippet=SNIPPET, file="a.py", line=4)
    assert res.data["verdict"] == "variants"
    assert res.data["variants"][0]["file"] == "b.py"
    assert "not a proven bug" in res.content and res.data["bound"]


def test_pattern_building():
    rx = regex_from_snippet(SNIPPET)
    assert "os\\.path\\.exists" in rx and "(?P=v0)" in rx
    rule = semgrep_rule(SNIPPET, "python")
    assert "languages: [python]" in rule and "$V1" in rule and "open($V1" in rule
    with pytest.raises(VariantError):
        regex_from_snippet("   \n")
    out = parse_semgrep(
        '{"results": [{"path": "a.py", "start": {"line": 4}, "extra": {"lines": "x"}},'
        ' {"path": "b.py", "start": {"line": 9}, "extra": {"lines": "y"}}]}',
        "a.py",
        4,
    )
    assert [(v.file, v.line) for v in out] == [("b.py", 9)]


class _Agent:
    def __init__(self):
        self.targets = []

    def investigate(self, target, hint):
        self.targets.append(target)
        if target != "a.py":
            return InvestigationResult()
        ce = {"ok": False, "bound": "b", "violated": "toctou", "trace": [{"thread": 0, "op": "x"}]}
        lead = Lead(
            ce,
            ReproSpec(f"{sys.executable} check.py", "check.py"),
            variant={"snippet": SNIPPET, "file": "a.py", "line": 4},
        )
        return InvestigationResult(counterexample=ce, leads=[lead])


def test_proven_finding_queues_the_variant(repo, store, settings):
    orch = Orchestrator(store=store, settings=settings)
    job = orch.create_job(repo_path=str(repo), hint="x", target_modules=["a.py"])
    agent = _Agent()
    orch.run(job, agent=agent)
    assert len(job.findings) == 1
    assert job.variant_targets == ["b.py"]
    assert agent.targets == ["a.py", "b.py"]
    leads = [c for c in job.candidates if c.target == "b.py:4"]
    assert leads and not leads[0].proven and "variant" in leads[0].description
    assert len(job.findings) == 1, "a variant match is a lead, never a finding"
    assert store.load(job.id).variant_targets == ["b.py"]
