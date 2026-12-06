"""Overhaul Stream B1: honest reasoning effort capabilities across adapters, cheaper subagent routing, and run_view live peek."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from sqlalchemy import select

from semechka.adapters import llamacpp as lc
from semechka.adapters.llamacpp import LlamaCppAdapter
from semechka.adapters.ollama import OllamaAdapter
from semechka.adapters.openai_compat import OpenAICompatAdapter
from semechka.adapters.sarness import SarnessAdapter
from semechka.models import Backend, Model, ModelGrant
from semechka.models_tenancy import Org
from semechka.work import events, llm, modelcaps, runs
from semechka.work.models import WkAgent, WkRun, WorkConversation, WorkProfile, WorkProject

from . import fake_work2_router as fr
from .test_work2_models import (
    ENABLED,
    GIB,
    chat_bodies,
    ids,
    meminfo,
    principal,
    reset,
    router_url,  # noqa: F401
    spark,       # noqa: F401
    stream,
    user_msg,
    wapp,        # noqa: F401
)
from .test_work2_profiles import enable_work


# =========================================================================================================================
# 1. Adapter reasoning effort & toggle forwarding
# =========================================================================================================================

def test_llamacpp_reasoning_levels_and_effort_forwarding(router_url, spark):
    assert lc.EFFORTS == ("minimal", "low", "medium", "high", "xhigh", "max")
    assert lc.reasoning_levels("gpt-oss-120b", True) == ["low", "medium", "high"]
    assert lc.reasoning_levels("gpt-oss-120b", False, effort_levels=["low", "medium", "high", "xhigh"]) == [
        "low", "medium", "high", "xhigh"
    ]
    assert lc.reasoning_levels("qwen3.8-27b", True) == ["on", "off"]
    assert lc.reasoning_levels("qwen3-4b-instruct-2507", False) == []

    fr.reset(loaded=["gpt-oss-120b", "qwen3.6-35b-a3b"])
    ad = LlamaCppAdapter(router_url, fr.KEY, {})

    async def go(model, params):
        return [e async for e in ad.chat_stream(model, user_msg("hi"), params)]

    asyncio.run(go("gpt-oss-120b", {"thinking": True, "reasoning_effort": "high"}))
    assert chat_bodies()[-1]["chat_template_kwargs"] == {"reasoning_effort": "high"}

    asyncio.run(go("gpt-oss-120b", {"reasoning_effort": "xhigh"}))
    assert chat_bodies()[-1]["chat_template_kwargs"] == {"reasoning_effort": "xhigh"}

    asyncio.run(go("gpt-oss-120b", {"thinking": False}))
    assert chat_bodies()[-1]["chat_template_kwargs"] == {"reasoning_effort": "low"}

    asyncio.run(go("qwen3.6-35b-a3b", {"thinking": True, "reasoning_effort": "max"}))
    body = chat_bodies()[-1]
    assert body["chat_template_kwargs"] == {"enable_thinking": True}
    assert body["reasoning_effort"] == "max"

    asyncio.run(go("qwen3.6-35b-a3b", {"thinking": False, "reasoning_effort": "high"}))
    body_off = chat_bodies()[-1]
    assert body_off["chat_template_kwargs"] == {"enable_thinking": False}
    assert "reasoning_effort" not in body_off


def test_openai_compat_forwards_all_extended_effort_levels(router_url, spark):
    fr.reset(loaded=["qwen3.6-35b-a3b"])
    ad = OpenAICompatAdapter(router_url, fr.KEY, {})

    async def go(params):
        return [e async for e in ad.chat_stream("qwen3.6-35b-a3b", user_msg("hi"), params)]

    for level in ("minimal", "low", "medium", "high", "xhigh", "max"):
        asyncio.run(go({"reasoning_effort": level}))
        assert chat_bodies()[-1]["reasoning_effort"] == level

    asyncio.run(go({"reasoning_effort": "bogus"}))
    assert "reasoning_effort" not in chat_bodies()[-1]

    asyncio.run(go({"thinking": False, "reasoning_effort": "high"}))
    assert "reasoning_effort" not in chat_bodies()[-1]


def test_ollama_and_sarness_translate_toggle_and_effort_params(monkeypatch):
    captured_ollama: list[dict] = []
    captured_sarness: list[dict] = []

    class FakeStreamResponse:
        def __init__(self, lines: list[str], status_code: int = 200):
            self._lines = lines
            self.status_code = status_code

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aread(self):
            return b""

        async def aiter_lines(self):
            for line in self._lines:
                yield line

    class FakeAsyncClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, json=None, headers=None):
            if "/api/chat" in url:
                captured_ollama.append(json)
                return FakeStreamResponse(ollama_lines)
            captured_sarness.append(json)
            return FakeStreamResponse(sarness_lines)

    ollama_lines = [
        json.dumps({"message": {"content": "ok"}, "done": False}),
        json.dumps({"message": {}, "done": True, "done_reason": "stop", "prompt_eval_count": 5, "eval_count": 2}),
    ]
    sarness_lines = [
        "data: " + json.dumps({"type": "delta", "content": "ok"}),
        "data: " + json.dumps({"type": "done", "finish_reason": "stop", "usage": {"prompt_tokens": 5, "completion_tokens": 2}}),
    ]

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    ol = OllamaAdapter("http://127.0.0.1:11434", None, {})

    async def run_ol(model, params):
        return [e async for e in ol.chat_stream(model, user_msg("hi"), params)]

    asyncio.run(run_ol("gpt-oss:20b", {"reasoning_effort": "high"}))
    assert captured_ollama[-1]["think"] == "high"
    asyncio.run(run_ol("qwen3:8b", {"reasoning_effort": "xhigh"}))
    assert captured_ollama[-1]["think"] is True
    asyncio.run(run_ol("qwen3:8b", {"thinking": False}))
    assert captured_ollama[-1]["think"] is False

    sr = SarnessAdapter("http://127.0.0.1:18000", "tok", {})

    async def run_sr(params):
        return [e async for e in sr.chat_stream("local:qwen3.6", user_msg("hi"), params)]

    asyncio.run(run_sr({"reasoning_effort": "max"}))
    assert captured_sarness[-1]["params"]["thinking"] is True
    assert captured_sarness[-1]["params"]["reasoning_effort"] == "max"
    asyncio.run(run_sr({"thinking": False}))
    assert captured_sarness[-1]["params"]["thinking"] is False
    assert "reasoning_effort" not in captured_sarness[-1]["params"]


def test_llm_client_forwards_extended_effort_only_when_supported(wapp, st, router_url):
    reset(st, loaded=["qwen3.6-35b-a3b"])
    mid_qwen = ids(st)["qwen3.6-35b-a3b"]
    # Toggle-only model: "xhigh" activates thinking without sending unsupported reasoning_effort
    stream(st, model_id=mid_qwen, messages=user_msg("PONG"), reasoning="xhigh")
    body_q = chat_bodies()[-1]
    assert body_q["chat_template_kwargs"] == {"enable_thinking": True}
    assert "reasoning_effort" not in body_q

    # OpenAI-compat model with declared effort_levels: forwards reasoning_effort="xhigh"
    with st.db.session() as s:
        b = Backend(
            name="OpenAI Compat",
            adapter="openai_compat",
            base_url=router_url,
            api_key_enc=st.vault.encrypt(fr.KEY, "backend"),
            enabled=True,
            options={},
        )
        s.add(b)
        s.flush()
        m = Model(
            backend_id=b.id,
            real_id="qwen3.6-35b-a3b",
            alias="Reasoning Effort Compat",
            enabled=True,
            available=True,
            capabilities=["chat", "tools"],
            meta={"context": 65536, "reasoning": True, "effort_levels": ["low", "medium", "high", "xhigh", "max"]},
        )
        s.add(m)
        s.flush()
        s.add(ModelGrant(model_id=m.id, subject_type="role", subject_id="owner", effect="allow"))
        s.commit()
        compat_id = m.id

    fr.CALLS.clear()
    stream(st, model_id=compat_id, messages=user_msg("PONG"), reasoning="xhigh")
    assert chat_bodies()[-1]["reasoning_effort"] == "xhigh"


# =========================================================================================================================
# 2. Honest modelcaps reasoning_mode, reasoning_levels, reasoning_default, effort_labels across adapters
# =========================================================================================================================

def test_modelcaps_honest_reasoning_descriptors_across_backends(wapp, st, router_url):
    with st.db.session() as s:
        infos = {i.real_id: i for i in modelcaps.list_models(st, s, principal(s))}

    oss = modelcaps.reasoning_descriptor(infos["gpt-oss-120b"])
    assert oss["reasoning_mode"] == "effort"
    assert oss["reasoning_levels"] == ["low", "medium", "high"]
    assert oss["reasoning_default"] == "medium"
    assert oss["effort_labels"]["low"] == "Light"
    assert oss["effort_labels"]["xhigh"] == "Extra High"
    assert oss["effort_labels"]["max"] == "Max"

    q36 = modelcaps.reasoning_descriptor(infos["qwen3.6-35b-a3b"])
    assert q36["reasoning_mode"] == "toggle"
    assert q36["reasoning_levels"] == ["on", "off"]
    assert q36["reasoning_default"] == "on"
    assert q36["effort_labels"]["off"] == "Off"
    assert q36["effort_labels"]["on"] == "On"

    q4b = modelcaps.reasoning_descriptor(infos["qwen3-4b-instruct-2507"])
    assert q4b["reasoning_mode"] == "none"
    assert q4b["reasoning_levels"] == []
    assert q4b["reasoning_default"] is None

    # Non-llamacpp adapters: openai_compat (effort & none), ollama (toggle & gpt-oss effort), sarness (toggle)
    with st.db.session() as s:
        b_oa = Backend(name="OA", adapter="openai_compat", base_url=router_url, enabled=True, options={})
        b_ol = Backend(name="OL", adapter="ollama", base_url="http://127.0.0.1:11434", enabled=True, options={})
        b_sr = Backend(name="SR", adapter="sarness", base_url="http://127.0.0.1:18000", enabled=True, options={})
        s.add_all([b_oa, b_ol, b_sr])
        s.flush()
        m_oa_eff = Model(
            backend_id=b_oa.id, real_id="o3-pro", alias="o3-pro", enabled=True, available=True,
            capabilities=["chat", "tools"],
            meta={"context": 65536, "reasoning": True, "effort_levels": ["low", "medium", "high", "xhigh", "max"]},
        )
        m_oa_none = Model(
            backend_id=b_oa.id, real_id="qwen3.5-0.8b", alias="qwen3.5-0.8b", enabled=True, available=True,
            capabilities=["chat"], meta={"context": 32768},
        )
        m_ol_tog = Model(
            backend_id=b_ol.id, real_id="qwen3:32b", alias="qwen3:32b", enabled=True, available=True,
            capabilities=["chat", "tools", "thinking"], meta={"context": 32768},
        )
        m_ol_oss = Model(
            backend_id=b_ol.id, real_id="gpt-oss:20b", alias="gpt-oss:20b", enabled=True, available=True,
            capabilities=["chat", "tools", "thinking"], meta={"context": 32768},
        )
        m_sr_tog = Model(
            backend_id=b_sr.id, real_id="local:gemma-4-26b", alias="Gemma 4", enabled=True, available=True,
            capabilities=["chat", "tools"], meta={"context": 32768, "reasoning": True},
        )
        s.add_all([m_oa_eff, m_oa_none, m_ol_tog, m_ol_oss, m_sr_tog])
        s.commit()

        d_oa_eff = modelcaps.reasoning_descriptor(modelcaps.info_for(st, s, m_oa_eff.id))
        d_oa_none = modelcaps.reasoning_descriptor(modelcaps.info_for(st, s, m_oa_none.id))
        d_ol_tog = modelcaps.reasoning_descriptor(modelcaps.info_for(st, s, m_ol_tog.id))
        d_ol_oss = modelcaps.reasoning_descriptor(modelcaps.info_for(st, s, m_ol_oss.id))
        d_sr_tog = modelcaps.reasoning_descriptor(modelcaps.info_for(st, s, m_sr_tog.id))

    assert d_oa_eff["reasoning_mode"] == "effort"
    assert d_oa_eff["reasoning_levels"] == ["low", "medium", "high", "xhigh", "max"]
    assert d_oa_none["reasoning_mode"] == "none" and d_oa_none["reasoning_levels"] == []
    assert d_ol_tog["reasoning_mode"] == "toggle" and d_ol_tog["reasoning_levels"] == ["on", "off"]
    assert d_ol_oss["reasoning_mode"] == "effort" and d_ol_oss["reasoning_levels"] == ["low", "medium", "high"]
    assert d_sr_tog["reasoning_mode"] == "toggle" and d_sr_tog["reasoning_levels"] == ["on", "off"]

    # models_payload keeps backward-compatible shape by default, and supports include_reasoning_meta=True
    with st.db.session() as s:
        i_eff = modelcaps.info_for(st, s, m_oa_eff.id)
    row_default = modelcaps.models_payload([i_eff])[0]
    assert "reasoning_mode" not in row_default
    row_rich = modelcaps.models_payload([i_eff], include_reasoning_meta=True)[0]
    assert row_rich["reasoning_mode"] == "effort"
    assert row_rich["reasoning_default"] == "medium"
    assert row_rich["effort_labels"]["xhigh"] == "Extra High"


def test_fit_reasoning_handles_extended_efforts():
    assert runs.fit_reasoning("xhigh", ["low", "medium", "high", "xhigh", "max"]) == "xhigh"
    assert runs.fit_reasoning("max", ["low", "medium", "high"]) == "high"
    assert runs.fit_reasoning("minimal", ["low", "medium", "high"]) == "low"
    assert runs.fit_reasoning("off", ["minimal", "low", "medium", "high"]) == "minimal"
    assert runs.fit_reasoning("xhigh", ["on", "off"]) == "on"
    assert runs.fit_reasoning("max", []) is None


# =========================================================================================================================
# 3. Subagent cheaper model routing & _prefs()
# =========================================================================================================================

def test_subagent_routing_honors_role_prefs_and_lightweight_defaults(wapp, st, spark):
    enable_work(wapp)
    m = ids(st)
    reset(st, loaded=["gpt-oss-120b", "qwen3-4b-instruct-2507"])
    meminfo(spark.mem, 40 * GIB)

    with st.db.session() as s:
        p = principal(s)
        org_id = s.execute(select(Org.id)).scalars().first()
        # 1) Lead on heavy gpt-oss-120b, no subagent pref -> subagent picks lightweight ROLE_DEFAULTS['subagent'] model
        prof = WorkProfile(
            org_id=org_id, owner_user_id=p.user_id, name="AutoSub",
            model_prefs={"orchestrator": m["gpt-oss-120b"]},
        )
        s.add(prof)
        s.flush()
        conv = WorkConversation(org_id=org_id, owner_user_id=p.user_id, profile_id=prof.id, title_enc="auto-sub")
        s.add(conv)
        s.flush()
        run = WkRun(org_id=org_id, user_id=p.user_id, profile_id=prof.id, conversation_id=conv.id,
                    title="run1", mode="auto", status="running")
        s.add(run)
        s.flush()
        lead = WkAgent(run_id=run.id, role="lead", title="Lead", model_id=m["gpt-oss-120b"], status="running")
        s.add(lead)
        s.flush()

        sub_auto = runs.choose_model(st, s, p, "subagent", run)
        assert sub_auto.real_id in ("qwen3-4b-instruct-2507", "qwen3.6-35b-a3b")
        assert sub_auto.real_id != "gpt-oss-120b"

        # 2) Explicit role preferences (subagent + research) in project/profile model_prefs
        proj = WorkProject(
            org_id=org_id, owner_user_id=p.user_id, profile_id=prof.id, name="RolePrefs",
            model_prefs={"subagent": m["qwen3-4b-instruct-2507"], "research": m["gemma-4-26b-a4b"]},
        )
        s.add(proj)
        s.flush()
        run.project_id = proj.id
        s.flush()

        assert runs.choose_model(st, s, p, "subagent", run).id == m["qwen3-4b-instruct-2507"]
        assert runs.choose_model(st, s, p, "coding", run).id == m["qwen3-4b-instruct-2507"]  # inherits subagent pref
        assert runs.choose_model(st, s, p, "research", run).id == m["gemma-4-26b-a4b"]      # role-specific override

        # 3) Explicit spawn/task requested model always wins over role prefs
        assert runs.choose_model(st, s, p, "subagent", run, requested="gpt-oss-120b").id == m["gpt-oss-120b"]

        # 4) Pool in model_prefs restricts candidates
        proj.model_prefs = {"pool": [m["qwen3-4b-instruct-2507"]]}
        s.flush()
        assert runs.choose_model(st, s, p, "research", run).id == m["qwen3-4b-instruct-2507"]


# =========================================================================================================================
# 4. run_view() live running_agents peek
# =========================================================================================================================

def test_run_view_includes_live_running_agents_without_leaking_reasoning(wapp, st):
    enable_work(wapp)
    m = ids(st)
    with st.db.session() as s:
        p = principal(s)
        org_id = s.execute(select(Org.id)).scalars().first()
        prof = WorkProfile(org_id=org_id, owner_user_id=p.user_id, name="LivePeek")
        s.add(prof)
        s.flush()
        conv = WorkConversation(org_id=org_id, owner_user_id=p.user_id, profile_id=prof.id, title_enc="live-peek")
        s.add(conv)
        s.flush()
        run = WkRun(org_id=org_id, user_id=p.user_id, profile_id=prof.id, conversation_id=conv.id,
                    title="live run", mode="auto", status="running")
        s.add(run)
        s.flush()
        lead = WkAgent(run_id=run.id, role="lead", title="Lead", model_id=m["qwen3.6-35b-a3b"], status="waiting")
        s.add(lead)
        s.flush()
        sub = WkAgent(run_id=run.id, parent_agent_id=lead.id, role="research", title="Scout",
                      model_id=m["qwen3-4b-instruct-2507"], status="running")
        s.add(sub)
        s.flush()

        hub = events.hub(st)
        hub.begin(run.id, sub.id)
        hub.delta(run.id, sub.id, "reasoning", "secret internal thought")
        hub.delta(run.id, sub.id, "text", "Drafting findings on energy costs...")

        view = runs.run_view(st, s, run)
        assert "running_agents" in view
        by_title = {a["title"]: a for a in view["running_agents"]}
        assert "Scout" in by_title
        assert by_title["Scout"]["doing"]["live"]["text"] == "Drafting findings on energy costs..."
        assert by_title["Scout"]["doing"]["live"]["reasoning"] == ""

        # Consistent with GET /runs?active=1
        s.commit()

    single = wapp.get(f"/api/work/v2/runs/{run.id}").json()
    active = wapp.get("/api/work/v2/runs?active=1").json()
    active_run = next(r for r in active if r["id"] == run.id)
    assert single["running_agents"] == active_run["agents"]

    with st.db.session() as s:
        r_row = s.get(WkRun, run.id)
        r_row.status = "succeeded"
        s.commit()
        done_view = runs.run_view(st, s, r_row)
        assert done_view["running_agents"] == []


# =========================================================================================================================
# 5. Qwen4 35B A3B on the Spark router: discovery, effort, context profiles, role defaults
# =========================================================================================================================
# The Spark serves Qwen4 as three router presets of one GGUF: the base (128K window, 2 slots), --long (128K on one slot) and
# --max (256K on one slot). It thinks by default; the chat template takes reasoning_effort low / high / xhigh and refuses max
# (HTTP 400), so the operator files list exactly those three.

QWEN4_IDS = ("qwen4-35b-a3b", "qwen4-35b-a3b--long", "qwen4-35b-a3b--max")


@pytest.fixture
def q4(spark, monkeypatch):
    """The Qwen4 presets in the fake router and in the spark-llm files the Spark has (same shape as the live operator files)."""
    from . import test_work2_models as twm

    monkeypatch.setattr(fr, "MODELS", (*fr.MODELS, *QWEN4_IDS))
    monkeypatch.setattr(twm, "ENABLED", [*twm.ENABLED, *QWEN4_IDS])
    gguf = "/secret/models/q4.gguf"
    mmproj = "/secret/models/q4.mmproj"
    presets = (
        "\n[qwen4-35b-a3b]\nmodel = {g}\nmmproj = {m}\nspec-type = none\nctx-size = 131072\nparallel = 2\n"
        "chat-template-file = /secret/templates/qwen4-effort-compat.jinja\n"
        "\n[qwen4-35b-a3b--long]\nmodel = {g}\nmmproj = {m}\nspec-type = none\nctx-size = 131072\nparallel = 1\n"
        "chat-template-file = /secret/templates/qwen4-effort-compat.jinja\n"
        "\n[qwen4-35b-a3b--max]\nmodel = {g}\nmmproj = {m}\nspec-type = none\nctx-size = 262144\nparallel = 1\n"
        "chat-template-file = /secret/templates/qwen4-effort-compat.jinja\n"
    ).format(g=gguf, m=mmproj)
    (spark.dir / "models.ini").write_text((spark.dir / "models.ini").read_text() + presets)
    mj = json.loads((spark.dir / "models.json").read_text())
    mj.append({"id": "qwen4-35b-a3b", "file": gguf, "mmproj": mmproj, "ctx": 65536, "parallel": 2, "vision": True,
               "reasoning": True, "reasoning_default": "high", "effort_levels": ["low", "high", "xhigh"], "est_mem_mb": 39000})
    (spark.dir / "models.json").write_text(json.dumps(mj))
    vf = json.loads((spark.dir / "models.verified.json").read_text())
    vf["models"]["qwen4-35b-a3b"] = {"tool_roundtrip": True, "context_retention": True, "coding_agent_compatible": True,
                                    "loaded_memory_mib": 38874}
    (spark.dir / "models.verified.json").write_text(json.dumps(vf))
    fr.reset()
    lc._FILE_CACHE.clear()
    modelcaps._FILE_CACHE.clear()
    return spark


def test_qwen4_is_listed_described_and_its_presets_share_the_base_effort(q4, wapp, st):
    from .test_work2_models import info, listing

    infos = listing(st)
    assert all(rid in infos for rid in QWEN4_IDS), sorted(infos)
    base = infos["qwen4-35b-a3b"]
    assert (base.family, base.backend_kind, base.label) == ("Qwen", "llamacpp", "qwen4-35b-a3b")
    assert base.caps.vision is True and base.caps.tools == "native"
    assert base.caps.context == 65536 and base.caps.parallel == 2  # 131072 window / 2 slots
    assert base.caps.work_ready is True

    d = modelcaps.reasoning_descriptor(base)
    assert (d["reasoning_mode"], d["reasoning_levels"], d["reasoning_default"]) == ("effort", ["low", "high", "xhigh"], "high")
    assert "max" not in d["reasoning_levels"]  # the template answers 400 to max

    # The presets run the same GGUF: they inherit the base's effort list and default, and their own windows.
    long_, mx = infos["qwen4-35b-a3b--long"], infos["qwen4-35b-a3b--max"]
    assert (long_.caps.context, long_.caps.parallel) == (131072, 1)
    assert (mx.caps.context, mx.caps.parallel) == (262144, 1)
    for x in (long_, mx):
        dx = modelcaps.reasoning_descriptor(x)
        assert (dx["reasoning_mode"], dx["reasoning_levels"], dx["reasoning_default"]) == ("effort", ["low", "high", "xhigh"], "high")
        assert x.caps.tools == "native" and x.caps.vision is True  # tool use measured on the base, same weights


def test_qwen4_effort_is_forwarded_and_chat_is_streamed(q4, wapp, st):
    reset(st, loaded=["qwen4-35b-a3b"], flags={"qwen4-35b-a3b": {"reasoning": True}})  # the fake streams reasoning_content
    evs = stream(st, model_id=ids(st)["qwen4-35b-a3b"], messages=user_msg("Reply with exactly one word: PONG"), reasoning="low")
    body = chat_bodies()[-1]
    assert body["reasoning_effort"] == "low"
    assert body.get("chat_template_kwargs", {}).get("enable_thinking") is not False  # thinking stays on, at low effort
    assert "".join(e.text for e in evs if e.kind == "text") == "PONG"
    assert any(e.kind == "reasoning" for e in evs)  # thinking arrives as reasoning, not as visible text


def test_qwen4_is_the_work_role_default_for_orchestrator_and_research(q4, wapp, st):
    from .test_work2_models import choose

    reset(st)
    assert choose(st, "orchestrator") == "qwen4-35b-a3b--long"
    assert choose(st, "research") == "qwen4-35b-a3b--max"
