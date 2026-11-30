"""0.22.2: what the person chooses in the Work composer really reaches the run: permissions, reasoning, context size."""
import types

import pytest

from semechka.adapters import llamacpp as lc
from semechka.work import gate, modelcaps, policy, runs
from semechka.work.tools import core


def _eff(ceiling, **kw):
    st = types.SimpleNamespace(settings=types.SimpleNamespace(value_for=lambda s, k, p: ceiling))
    base = {"profile_mode": None, "project_mode": None, "conversation_mode": None}
    return gate.effective_mode(st, None, None, **{**base, **kw})


def test_the_conversation_choice_wins_and_only_the_administrator_limits_it():
    assert _eff("full", profile_mode="ask", conversation_mode="full") == "full"     # was held at the profile's "ask"
    assert _eff("full", profile_mode="full", project_mode="auto") == "auto"
    assert _eff("full", profile_mode="full", project_mode="full", conversation_mode="ask") == "ask"
    assert _eff("auto", profile_mode="ask", conversation_mode="full") == "auto"
    assert _eff("full") == "ask"


def test_skip_permissions_asks_about_no_tool_but_still_refuses_the_host():
    class AnyState:
        def __getattr__(self, _):
            return None
    specs = core.registry(AnyState())
    assert {"run_command", "delete_file", "generate_video", "browser_click"} <= set(specs)
    for spec in specs.values():
        for args in ({}, {"network": True}, {"submit": True, "selector": "password"}):
            assert policy.evaluate(spec, args, "full")[2].decision == "auto", spec.name
    for cmd in ("cat /etc/shadow", "curl --unix-socket /run/podman/podman.sock http://x", "curl http://169.254.169.254/"):
        assert policy.evaluate(specs["run_command"], {"command": cmd}, "full")[2].decision == "deny", cmd


@pytest.mark.parametrize("choice,levels,sent", [
    ("off", ["on", "off"], "off"), ("on", ["on", "off"], "on"), ("high", ["on", "off"], "on"),
    ("high", ["low", "medium", "high"], "high"), ("off", ["low", "medium", "high"], "low"),
    ("on", ["low", "medium", "high"], None), ("high", [], None), ("off", [], None)])
def test_reasoning_is_put_in_the_models_own_terms(choice, levels, sent):
    assert runs.fit_reasoning(choice, levels) == sent


def test_reasoning_levels_and_context_profiles():
    assert lc.reasoning_levels("gpt-oss-120b", True) == ["low", "medium", "high"]
    assert lc.reasoning_levels("qwen3.8-27b", True) == ["on", "off"] and lc.reasoning_levels("qwen3-coder-next", False) == []
    for rid, base, prof in (("a", "a", ""), ("a--long", "a", "long"), ("a-extended--max", "a", "extended-max")):
        assert (modelcaps.base_id(rid), modelcaps.context_profile(rid)) == (base, prof)
