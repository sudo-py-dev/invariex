import sys

from invariex.agent import Agent, DryRunAgent, InvestigationResult, build_agent


def test_dryrun_finds_counterexample(tmp_path):
    agent = DryRunAgent(str(tmp_path), spec_module="invariex.specs.toctou")
    res = agent.investigate("toctou", "check then act")
    assert isinstance(res, InvestigationResult)
    assert res.counterexample is not None
    assert res.counterexample["ok"] is False


def test_dryrun_without_spec_finds_nothing(tmp_path):
    res = DryRunAgent(str(tmp_path)).investigate("x", "")
    assert res.counterexample is None
    assert res.transcript  # it recorded the no-op


def test_build_agent_falls_back_without_key(tmp_path):
    agent = build_agent(str(tmp_path), "claude-x", spec_module="invariex.specs.lost_update")
    assert isinstance(agent, DryRunAgent)
    assert isinstance(agent, Agent)  # satisfies the protocol


def test_build_agent_with_key_but_no_sdk_falls_back(tmp_path, monkeypatch):
    # Simulate a missing anthropic SDK (a None entry makes the import fail), so the
    # result does not depend on whether the llm extra is installed.
    monkeypatch.setitem(sys.modules, "anthropic", None)
    agent = build_agent(
        str(tmp_path), "claude-x", spec_module="invariex.specs.lost_update", api_key="sk-test"
    )
    assert isinstance(agent, DryRunAgent)


def test_payload_json_is_valid_and_bounded():
    import json

    from invariex.agent.claude import _payload_json

    small = {"ok": True, "content": "fine", "data": {"seen": {1, 2}}}
    assert json.loads(_payload_json(small))["data"]["seen"] in ("{1, 2}", "{2, 1}")
    big = {"ok": False, "content": 'q"\\' * 9000, "data": {"x": "y" * 9000}}
    text = _payload_json(big, limit=8000)
    assert len(text) <= 8000
    parsed = json.loads(text)
    assert parsed["truncated"] is True and "data" not in parsed
    assert parsed["content"].endswith("...[truncated]")
