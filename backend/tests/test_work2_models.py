"""Semechka Work, workstream "models": the capability registry (work/modelcaps.py), the unified model client (work/llm.py), the
per-model scheduler cap, the adapter pass-through changes and the Spark probe script (scripts/spark/work2_probe.py).

Only EXTERNAL services are faked: tests/fake_work2_router.py stands in for the Spark's llama.cpp router (scripted answers, no
model), temporary files stand in for the operator's spark-llm directory and /proc/meminfo, and in the probe-script tests the
Spark Control status and MemAvailable readers are replaced. Everything else (database, access rules, scheduler, adapters, the
JSON-schema validator, the battery) is the real code."""
import asyncio
import importlib.util
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from semechka import catalog_svc, chat_svc, services
from semechka.adapters import AdapterError
from semechka.adapters import llamacpp as lc
from semechka.adapters.llamacpp import LlamaCppAdapter
from semechka.adapters.openai_compat import OpenAICompatAdapter
from semechka.models import Backend, Model, ModelGrant, User
from semechka.scheduler import QueueFull, Scheduler
from semechka.work import llm, modelcaps, proto
from semechka.work.contracts import ROLES, ModelClient
from semechka.work.models import WkModelProbe

from . import fake_work2_router as fr
from .conftest import PW, Api, Server, _free_port, make_user

GIB = 1024  # MiB

INI = """version = 1

[*]
ctx-size = 32768
parallel = 2

[qwen3.6-35b-a3b]
model = /secret/models/q36.gguf
ctx-size = 131072
parallel = 2

[qwen3.6-35b-a3b--long]
model = /secret/models/q36.gguf
ctx-size = 262144
parallel = 1

[qwen3-4b-instruct-2507]
model = /secret/models/q4b.gguf
ctx-size = 65536

[gemma-4-26b-a4b]
model = /secret/models/g4.gguf
mmproj = /secret/models/g4.mmproj
ctx-size = 131072

[qwen3-coder-next]
model = /secret/models/coder.gguf
ctx-size = 131072

[gpt-oss-120b]
model = /secret/models/oss.gguf
ctx-size = 131072

[tiny-1b]
model = /secret/models/tiny.gguf
ctx-size = 16384

[olmo-json-7b]
model = /secret/models/olmo.gguf

[qwen3.8-27b]
model = /secret/models/q38.gguf
ctx-size = 131072
parallel = 1

[qwen3.8-27b--long]
model = /secret/models/q38-retrained.gguf
ctx-size = 262144
parallel = 1

[notools-12b]
model = /secret/models/nt.gguf

[qwen3-embedding-0.6b]
model = /secret/models/emb.gguf
embeddings = true
"""

MODELS_JSON = [  # deliberately stale for qwen3.6 (65536 / 2): models.ini is what the router runs
    {"id": "qwen3.6-35b-a3b", "file": "/secret/models/q36.gguf", "ctx": 65536, "parallel": 2, "reasoning": True, "est_mem_mb": 31000},
    {"id": "gemma-4-26b-a4b", "file": "/secret/models/g4.gguf", "mmproj": "/secret/models/g4.mmproj", "ctx": 131072, "parallel": 2,
     "vision": True, "reasoning": True, "est_mem_mb": 21000},
    {"id": "qwen3-coder-next", "file": "/secret/models/coder.gguf", "ctx": 131072, "parallel": 2, "est_mem_mb": 50000},
    {"id": "olmo-json-7b", "file": "/secret/models/olmo.gguf", "ctx": 32768, "parallel": 2, "est_mem_mb": 6000},
    {"id": "qwen3.8-27b", "file": "/secret/models/q38.gguf", "ctx": 131072, "parallel": 1, "licence": "non-commercial research licence"},
]

VERIFIED = {"measured": "2026-11-10 via the operator's tool round-trip script", "models": {
    "qwen3.6-35b-a3b": {"tool_roundtrip": True, "context_retention": True, "coding_agent_compatible": True, "loaded_memory_mib": 30 * GIB},
    "qwen3-4b-instruct-2507": {"tool_roundtrip": True, "context_retention": True, "coding_agent_compatible": False,
                               "loaded_memory_mib": 8 * GIB},
    "gemma-4-26b-a4b": {"tool_roundtrip": True, "context_retention": True, "loaded_memory_mib": 20 * GIB},
    "gpt-oss-120b": {"tool_roundtrip": True, "context_retention": True, "coding_agent_compatible": True, "loaded_memory_mib": 63 * GIB},
    "tiny-1b": {"tool_roundtrip": True, "context_retention": True},
    "qwen3.8-27b": {"tool_roundtrip": True, "context_retention": True, "loaded_memory_mib": 30 * GIB},
    "notools-12b": {"tool_roundtrip": False, "context_retention": False, "loaded_memory_mib": 12 * GIB},
}}

PROFILES = {"generated": "2026-11-25T10:00:00", "router_build": "test", "models": {
    "qwen3.6-35b-a3b": {"profiles": {
        "base": {"id": "qwen3.6-35b-a3b", "ctx": 131072, "slots": 2, "window": 65536, "mem_gib": 29.6, "mem_peak_gib": 31.0, "load_s": 31,
                 "tested": {"gen_tps": 61.5, "pp_tps": 1900, "ttft_ms": 180, "needle_pass": True, "quality": 0.9, "date": "2026-11-25"}},
        "long": {"id": "qwen3.6-35b-a3b--long", "ctx": 262144, "slots": 1, "window": 262144, "mem_gib": 33.0,
                 "tested": {"quality": 0.88, "date": "2026-11-25"}}}},
    "qwen3-coder-next": {"profiles": {"base": {"id": "qwen3-coder-next", "ctx": 131072, "slots": 2, "window": 65536, "mem_gib": 48.5}}},
    "gpt-oss-120b": {"profiles": {"base": {"id": "gpt-oss-120b", "ctx": 131072, "slots": 2, "window": 65536, "mem_gib": 63.5}}},
}}

ENABLED = ["qwen3.6-35b-a3b", "qwen3.6-35b-a3b--long", "qwen3-4b-instruct-2507", "gemma-4-26b-a4b", "qwen3-coder-next", "gpt-oss-120b",
           "tiny-1b", "olmo-json-7b", "qwen3.8-27b", "notools-12b"]  # qwen3.8-27b--long stays disabled (administrator-only)


def meminfo(path, avail_mib):
    path.write_text(f"MemTotal:       {121 * GIB * 1024} kB\nMemFree:        1 kB\nMemAvailable:   {avail_mib * 1024} kB\n")


def clear_caches(st=None):
    modelcaps._FILE_CACHE.clear()
    lc._FILE_CACHE.clear()
    if st is not None:
        modelcaps._cache(st).clear()


@pytest.fixture(scope="module")
def router_url():
    srv = Server(fr.app, _free_port())
    srv.start()
    yield f"http://127.0.0.1:{srv.port}/v1"
    srv.stop()


@pytest.fixture
def spark(tmp_path, monkeypatch):
    d = tmp_path / "spark-llm"
    d.mkdir()
    (d / "models.ini").write_text(INI)
    (d / "models.json").write_text(json.dumps(MODELS_JSON))
    (d / "models.verified.json").write_text(json.dumps(VERIFIED))
    (d / "profiles.json").write_text(json.dumps(PROFILES))
    mem = tmp_path / "meminfo"
    meminfo(mem, 100 * GIB)
    monkeypatch.setenv("SEMECHKA_SPARK_LLM_DIR", str(d))
    monkeypatch.setenv("SEMECHKA_MEMINFO_PATH", str(mem))
    monkeypatch.setattr(lc, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(lc, "STATUS_EVERY", 0.1)
    fr.reset()
    clear_caches()
    return SimpleNamespace(dir=d, mem=mem)


@pytest.fixture
def wapp(app, st, router_url, spark):
    """A completed install whose one backend is the (fake) llama.cpp router, with ENABLED models granted to owner + member."""
    api = Api(app)
    from semechka.routers.setup import ensure_setup_token
    r = api.post("/api/setup/complete", headers={"x-setup-token": ensure_setup_token(st)}, json={
        "owner": {"email": "owner@example.test", "password": PW, "display_name": "Olga Owner"}, "preset": "business",
        "settings": {"privacy.chat_retention_days": 30, "auth.mfa_policy": "optional"},
        "backend": {"adapter": "llamacpp", "base_url": router_url, "api_key": fr.KEY},
        "enable_models": ENABLED})
    assert r.status_code == 200, r.text
    api.csrf = api.get("/api/me").json()["csrf"]
    reset(st)
    return api


def reset(st, **kw):
    fr.reset(**kw)
    modelcaps._cache(st).clear()


def ids(st) -> dict[str, str]:
    with st.db.session() as s:
        return {m.real_id: m.id for m in s.execute(select(Model)).scalars()}


def backend_id(st) -> str:
    with st.db.session() as s:
        return s.execute(select(Backend.id)).scalar_one()


def principal(s, email="owner@example.test"):
    return services.load_principal(s, s.execute(select(User).where(User.email == email)).scalar_one())


def listing(st, email="owner@example.test", **kw) -> dict:
    with st.db.session() as s:
        return {i.real_id: i for i in modelcaps.list_models(st, s, principal(s, email), **kw)}


def choose(st, role, email="owner@example.test", **kw):
    kw.setdefault("prefs", {})
    with st.db.session() as s:
        i = modelcaps.choose(st, s, principal(s, email), role, **kw)
    return i.real_id if i else None


def info(st, real_id):
    with st.db.session() as s:
        return modelcaps.info_for(st, s, ids(st)[real_id])


def model_calls(*kinds):
    return [c for c in fr.CALLS if c[0] in kinds]


def chat_bodies():
    return [c[1] for c in fr.CALLS if c[0] == "chat"]


def stream(st, **kw):
    async def go():
        return [e async for e in llm.get_client(st).stream(**kw)]
    return asyncio.run(go())


def probe(st, real_id, **kw):
    kw.setdefault("allow_load", True)
    with st.db.session() as s:
        return asyncio.run(modelcaps.probe(st, s, ids(st)[real_id], **kw))


def user_msg(text):
    return [{"role": "user", "content": text}]


# =========================================================================================================================
# Registry: layering and evidence
# =========================================================================================================================

def test_registry_layers_every_source_with_its_evidence(wapp, st):
    infos = listing(st)
    assert "qwen3-embedding-0.6b" not in infos  # embedding models are never Work models
    q = infos["qwen3.6-35b-a3b"]
    assert (q.family, q.backend_kind, q.state, q.label) == ("Qwen", "llamacpp", "unloaded", "qwen3.6-35b-a3b")
    c = q.caps
    assert (c.context, c.parallel) == (65536, 2)  # models.ini 131072 / 2 slots, not the stale models.json 65536 / 2
    assert c.evidence["context"]["source"] == "models.ini ctx-size / parallel" and c.evidence["context"]["ctx_size"] == 131072
    assert "drift" in c.evidence["context"]
    assert c.memory_gib == 29.6 and c.evidence["memory"]["source"].startswith("profiles.json") and c.evidence["memory"]["peak_gib"] == 31.0
    assert c.tools == "native" and c.evidence["tools"]["source"] == "models.verified.json" and c.evidence["tools"]["date"] == "2026-11-10"
    assert c.work_ready and c.evidence["retention"] == {"value": True, "source": "models.verified.json"}
    assert c.evidence["coding_agent"]["value"] is True and c.evidence["perf"]["quality"] == 0.9 and c.evidence["perf"]["gen_tps"] == 61.5
    assert c.structured is False and c.evidence["structured"]["source"] == "none"  # never claimed without a probe
    assert c.reasoning is True and c.evidence["reasoning"]["source"].startswith("models.json")
    assert c.limitations == []

    long = infos["qwen3.6-35b-a3b--long"].caps  # a context profile of the same weights inherits the measured tool use
    assert (long.context, long.parallel, long.memory_gib) == (262144, 1, 33.0)
    assert long.tools == "native" and long.evidence["tools"]["inherited_from"] == "qwen3.6-35b-a3b"
    assert any("qwen3.6-35b-a3b (same weights)" in x for x in long.limitations)

    other = infos["qwen3.8-27b--long"].caps  # other weights behind a profile id: nothing is inherited
    assert other.tools == "none" and not other.work_ready
    assert any("has not been measured" in x for x in other.limitations)
    assert any("administrator permissions" in x for x in other.limitations)  # disabled: the owner reaches it via models.use_all

    g = infos["gemma-4-26b-a4b"].caps
    assert g.vision and g.evidence["vision"]["source"] and g.context == 65536 and g.memory_gib == 20.0
    assert "measured at an older window" in g.evidence["memory"]["source"]

    coder = infos["qwen3-coder-next"].caps
    assert coder.tools == "none" and not coder.work_ready and coder.evidence["tools"]["source"] == "none"

    tiny = infos["tiny-1b"].caps
    assert tiny.tools == "native" and tiny.context == 8192 and not tiny.work_ready
    assert any("below the Work minimum (16384)" in x for x in tiny.limitations)

    nt = infos["notools-12b"].caps
    assert nt.tools == "none" and nt.evidence["retention"]["value"] is False and not nt.work_ready
    assert "Did not call tools in the measured check." in nt.limitations

    lic = infos["qwen3.8-27b"].caps
    assert lic.work_ready and lic.evidence["licence"]["restricted"] and any(x.startswith("Licence:") for x in lic.limitations)
    assert not model_calls("load", "unload", "chat")


def test_a_running_model_reports_its_real_window_and_state(wapp, st):
    reset(st, loaded=["qwen3.6-35b-a3b"], n_ctx={"qwen3.6-35b-a3b": 60000})
    q = listing(st)["qwen3.6-35b-a3b"]
    assert q.state == "loaded" and q.caps.context == 60000 and q.caps.evidence["context"]["source"] == "router (running model)"


def test_administrator_settings_and_learned_windows_narrow_the_claims(wapp, st):
    m = ids(st)
    with st.db.session() as s:
        s.get(Model, m["qwen3.6-35b-a3b"]).defaults = {"ctx": 20000}
        s.get(Model, m["gemma-4-26b-a4b"]).profile = {"capabilities": ["chat", "vision"]}  # the admin's list omits tools
        s.commit()
    chat_svc.learned(st)[m["qwen3-4b-instruct-2507"]] = {"n_ctx": 18000}
    infos = listing(st)
    q = infos["qwen3.6-35b-a3b"].caps
    assert q.context == 20000 and q.evidence["context"]["narrowed_by"] == ["administrator's context setting"]
    assert infos["qwen3-4b-instruct-2507"].caps.context == 18000
    g = infos["gemma-4-26b-a4b"].caps
    assert g.tools == "none" and g.evidence["tools"]["source"] == "admin" and not g.work_ready
    chat_svc.learned(st).clear()


def test_router_down_means_unavailable_never_a_guess(wapp, st):
    with st.db.session() as s:
        b = s.execute(select(Backend)).scalar_one()
        b.base_url = f"http://127.0.0.1:{_free_port()}/v1"
        s.commit()
    clear_caches(st)
    q = listing(st)["qwen3.6-35b-a3b"]
    assert q.state == "unavailable" and "did not answer" in q.caps.limitations[0]
    assert choose(st, "subagent") is None


def test_models_payload_shape_and_no_paths_or_keys(wapp, st):
    infos = list(listing(st).values())
    rows = modelcaps.models_payload(infos)
    assert len(rows) == len(infos)
    keys = {"id", "label", "family", "backend", "backend_id", "state", "context", "tools", "structured", "reasoning", "vision",
            "reasoning_levels", "base", "context_profile", "streaming", "parallel", "memory_gib", "work_ready", "limitations", "evidence", "icon"}
    assert all(set(r) == keys for r in rows)
    # the icon is the one Chat shows (catalog_svc.profile_of): only these fields, and a logo is always a bundled web address
    icons = [r["icon"] for r in rows if r["icon"] is not None]
    assert icons, "no model has an icon, so its contents are not checked"
    for icon in icons:
        assert icon and set(icon) <= {"asset", "logo", "mask", "dark", "mark", "tone"}
        for k in ("logo", "dark"):
            if k in icon:
                assert icon[k].startswith(catalog_svc.LOGO_BASE) and ".." not in icon[k]
    q = next(r for r in rows if r["label"] == "qwen3.6-35b-a3b")
    assert q["backend"] == "llamacpp" and q["tools"] == "native" and q["context"] == 65536 and q["work_ready"] is True
    long = next(r for r in rows if r["label"].startswith("qwen3.6-35b-a3b--long"))     # a context size of the same model
    assert (long["base"], long["context_profile"]) == ("qwen3.6-35b-a3b", "long") and (q["base"], q["context_profile"]) == ("qwen3.6-35b-a3b", "")
    blob = json.dumps(rows)
    assert "/secret" not in blob and fr.KEY not in blob and "llama-server" not in blob


# =========================================================================================================================
# Access rules (same as Chat)
# =========================================================================================================================

def test_access_rules_match_chat(wapp, app, st):
    member = make_user(wapp, app, "mia@example.test")
    mine = listing(st, "mia@example.test")
    assert "qwen3.8-27b--long" not in mine and "qwen3.6-35b-a3b" in mine  # disabled models only for models.use_all holders
    assert not any("administrator permissions" in x for i in mine.values() for x in i.caps.limitations)
    m = ids(st)
    with st.db.session() as s:
        s.add(ModelGrant(model_id=m["gemma-4-26b-a4b"], subject_type="user", subject_id=member.user_id, effect="deny"))
        s.commit()
    assert "gemma-4-26b-a4b" not in listing(st, "mia@example.test")
    with st.db.session() as s:
        assert modelcaps.get_model(st, s, principal(s, "mia@example.test"), m["gemma-4-26b-a4b"]) is None
        assert modelcaps.get_model(st, s, principal(s), m["gemma-4-26b-a4b"]).real_id == "gemma-4-26b-a4b"
    assert choose(st, "review", "mia@example.test") != "gemma-4-26b-a4b"
    # the client re-checks access itself
    evs = stream(st, model_id=m["qwen3.8-27b--long"], messages=user_msg("hi"), user_id=member.user_id)
    assert evs[-1].kind == "error" and evs[-1].error_kind == "permanent" and not chat_bodies()


def test_organisation_allow_list_narrows_the_list(wapp, st):
    from semechka.models_tenancy import Org
    m = ids(st)
    with st.db.session() as s:
        o = Org(slug="acme-w2", name="Acme", policy={"models": [m["qwen3-4b-instruct-2507"]]})
        s.add(o)
        s.commit()
        oid = o.id
    assert list(listing(st, org_id=oid)) == ["qwen3-4b-instruct-2507"]
    assert choose(st, "subagent", prefs={"org_id": oid}) == "qwen3-4b-instruct-2507"


# =========================================================================================================================
# choose(): role defaults, residency, memory, caps per run, and the no-load guarantee
# =========================================================================================================================

def test_listing_and_choosing_never_load_or_call_a_model(wapp, st):
    reset(st)
    listing(st)
    for role in ROLES:
        choose(st, role)
        choose(st, role, need={"vision"})
    with st.db.session() as s:
        for mid in ids(st).values():
            modelcaps.get_model(st, s, principal(s), mid)
    assert not model_calls("load", "unload", "chat")
    assert all(v["state"] == "unloaded" for v in fr.STATE.values())


def test_choose_follows_the_role_defaults_and_prefers_resident_models(wapp, st):
    assert choose(st, "subagent") == "qwen3.6-35b-a3b"
    assert choose(st, "orchestrator") == "qwen3.6-35b-a3b--long"
    assert choose(st, "review") == "gemma-4-26b-a4b"
    reset(st, loaded=["qwen3-4b-instruct-2507"])
    assert choose(st, "subagent") == "qwen3-4b-instruct-2507"  # already resident: no load, no eviction
    assert choose(st, "subagent", prefer_loaded=False) == "qwen3.6-35b-a3b"
    assert choose(st, "coding") == "qwen3.6-35b-a3b"  # coding evidence; the 4B has coding_agent_compatible false
    reset(st, loaded=["gpt-oss-120b"])
    assert choose(st, "coding") == "gpt-oss-120b"


def test_choose_skips_models_that_would_not_fit_in_memory_now(wapp, st, spark):
    meminfo(spark.mem, 20 * GIB)
    assert choose(st, "subagent") == "qwen3-4b-instruct-2507"  # 8 GiB + 8 GiB headroom fits; 29.6 GiB does not
    reset(st, loaded=["qwen3.6-35b-a3b"])
    assert choose(st, "subagent") == "qwen3.6-35b-a3b"  # a loaded model needs no new memory


def test_choose_requirements_explicit_choice_pool_exclude_family(wapp, st):
    m = ids(st)
    assert choose(st, "subagent", need={"vision"}) == "gemma-4-26b-a4b"
    assert choose(st, "subagent", need={"structured"}) is None  # nobody measured structured output yet
    assert choose(st, "subagent", need={"ctx>=200000"}) == "qwen3.6-35b-a3b--long"
    assert choose(st, "subagent", prefs={"subagent": "qwen3.8-27b"}) == "qwen3.8-27b"  # explicit choice wins over the licence avoid
    assert choose(st, "subagent", prefs={"subagent": m["tiny-1b"]}) == "qwen3.6-35b-a3b"  # not work-ready: ignored
    assert choose(st, "subagent", pool=[m["qwen3-4b-instruct-2507"]]) == "qwen3-4b-instruct-2507"
    assert choose(st, "subagent", exclude={"qwen3.6-35b-a3b"}) == "qwen3.6-35b-a3b--long"
    gem = info(st, "gemma-4-26b-a4b")
    picked = choose(st, "review", prefs={"avoid_family": gem.family})
    assert picked and info(st, picked).family != gem.family
    # never picked automatically: restricted licence; big models outside the role list
    for role in ROLES:
        assert choose(st, role) != "qwen3.8-27b"
    with pytest.raises(ValueError):
        choose(st, "janitor")
    with pytest.raises(ValueError):
        choose(st, "subagent", need={"telepathy"})


def test_choose_caps_the_distinct_models_of_one_run(wapp, st):
    m = ids(st)
    in_run = [m["qwen3-4b-instruct-2507"], m["gemma-4-26b-a4b"]]
    assert choose(st, "subagent", prefs={"in_run": in_run, "max_models_per_run": 2}) == "qwen3-4b-instruct-2507"
    assert choose(st, "orchestrator", prefs={"in_run": in_run, "max_models_per_run": 2}) in ("qwen3-4b-instruct-2507", "gemma-4-26b-a4b")
    assert choose(st, "subagent", prefs={"in_run": in_run, "max_models_per_run": 3}) == "qwen3-4b-instruct-2507"  # resident first
    # none of the run's models meets the requirement: the cap gives way to it
    assert choose(st, "coding", need={"coding"}, prefs={"in_run": in_run, "max_models_per_run": 2}) == "qwen3.6-35b-a3b"


def test_automatic_choice_never_picks_a_disabled_model_even_for_models_use_all(wapp, st):
    """Live finding (w2live, 2026-11-30): the owner holds models.use_all, so Work listed every router variant; the automatic
    orchestrator choice was a DISABLED --long profile, which the router would have loaded next to the base model."""
    m = ids(st)
    with st.db.session() as s:
        s.get(Model, m["qwen3.6-35b-a3b--long"]).enabled = False
        s.commit()
    reset(st)
    assert "qwen3.6-35b-a3b--long" in listing(st)                       # still listed (the owner may name it)
    for role in ROLES:
        assert choose(st, role) != "qwen3.6-35b-a3b--long"
    assert choose(st, "orchestrator") == "qwen3.6-35b-a3b"
    assert choose(st, "subagent", need={"ctx>=200000"}) is None          # the only model that fits is disabled
    assert choose(st, "orchestrator", prefs={"orchestrator": "qwen3.6-35b-a3b--long"}) == "qwen3.6-35b-a3b--long"
    assert not model_calls("load", "unload", "chat")


# =========================================================================================================================
# Scheduler: optional per-model cap
# =========================================================================================================================

def _sub(s, user, model, limit=None, backend_limit=3):
    return s.submit(backend_id="b", user_id=user, user_label=user, backend_limit=backend_limit, user_limit=3, model_id=model,
                    model_limit=limit)


def test_scheduler_per_model_cap_lets_other_models_go_ahead():
    s = Scheduler()
    a1, a2, b1 = _sub(s, "u1", "A", 1), _sub(s, "u2", "A", 1), _sub(s, "u3", "B", 1)
    assert (a1.state, a2.state, b1.state) == ("running", "waiting", "running")
    assert s.describe_wait(a2)["reason"] == "model_busy"
    a1.release()
    assert a2.state == "running"
    assert s.model_load("b") == {"A": {"running": 1, "waiting": 0}, "B": {"running": 1, "waiting": 0}}


def test_scheduler_without_model_limit_behaves_as_before():
    s = Scheduler()
    a1, a2 = _sub(s, "u1", "A"), _sub(s, "u2", "A")
    assert (a1.state, a2.state) == ("running", "running") and a1.model_limit == 0
    c = _sub(s, "u3", "A", backend_limit=2)
    assert c.state == "waiting" and "reason" not in s.describe_wait(c)  # only the backend limit applies


def test_scheduler_counts_uncapped_chat_tickets_against_the_cap():
    s = Scheduler()
    chat = _sub(s, "u1", "A")  # a Chat request carries no model_limit, but it occupies a slot of model A
    work = _sub(s, "u2", "A", 1)
    assert work.state == "waiting"
    chat.release()
    assert work.state == "running"


def test_scheduler_model_limit_two_and_queue_order():
    s = Scheduler()
    a = [_sub(s, f"u{i}", "A", 2, backend_limit=4) for i in range(3)]
    b = _sub(s, "u9", "B", 2, backend_limit=4)
    assert [t.state for t in a] == ["running", "running", "waiting"] and b.state == "running"
    a[0].release()
    assert a[2].state == "running"


# =========================================================================================================================
# The model client: native tools, JSON fallback, structured output, errors, cancellation
# =========================================================================================================================

def test_client_is_a_model_client_and_streams_text_reasoning_usage(wapp, st):
    reset(st, loaded=["qwen3.6-35b-a3b"])
    client = llm.get_client(st)
    assert isinstance(client, ModelClient) and llm.get_client(st) is client
    evs = stream(st, model_id=ids(st)["qwen3.6-35b-a3b"], messages=user_msg("Reply with exactly one word: PONG"))
    kinds = [e.kind for e in evs]
    assert kinds[-2:] == ["usage", "done"] and "reasoning" in kinds
    assert "".join(e.text for e in evs if e.kind == "text") == "PONG"
    assert "".join(e.text for e in evs if e.kind == "reasoning") == "Let me work it out."
    u = evs[-2].usage
    assert u["prompt_tokens"] == 20 and u["completion_tokens"] == 7 and u["attempts"] == 1 and u["ttft_s"] is not None
    assert evs[-1].finish_reason == "stop"
    assert st.scheduler.model_load(backend_id(st)) == {}  # the slot was released
    body = chat_bodies()[-1]
    assert "tools" not in body and "response_format" not in body


def test_client_takes_a_status_while_a_cold_model_loads(wapp, st):
    reset(st)
    evs = stream(st, model_id=ids(st)["qwen3-4b-instruct-2507"], messages=user_msg("Reply with exactly one word: PONG"))
    assert any(e.kind == "status" and e.text.startswith("Loading qwen3-4b-instruct-2507") for e in evs)
    assert evs[-1].kind == "done" and model_calls("load") == [("load", {"model": "qwen3-4b-instruct-2507"})]


def test_native_tool_calls_arrive_complete_in_openai_form(wapp, st):
    reset(st, loaded=["qwen3.6-35b-a3b"])
    mid = ids(st)["qwen3.6-35b-a3b"]
    evs = stream(st, model_id=mid, messages=user_msg("How big is /data/report.txt?"), tools=[proto.FILE_TOOL])
    calls = [e.tool_call for e in evs if e.kind == "tool_call"]
    assert calls == [{"id": "call_0", "name": "get_file_size", "arguments": json.dumps({"path": "/data/report.txt"})}]
    assert [e.kind for e in evs][-3:] == ["tool_call", "usage", "done"] and evs[-1].finish_reason == "tool_calls"
    assert chat_bodies()[-1]["tools"] == [proto.FILE_TOOL]
    evs = stream(st, model_id=mid, messages=user_msg("weather and time"), tools=[proto.WEATHER_TOOL, proto.TIME_TOOL])
    assert [(e.tool_call["id"], e.tool_call["name"]) for e in evs if e.kind == "tool_call"] == [("call_0", "get_weather"),
                                                                                                ("call_1", "get_time")]
    # the tool result goes back in OpenAI form and the model answers with it
    hist = user_msg("How big is /data/report.txt?") + [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "call_0", "type": "function", "function": {
            "name": "get_file_size", "arguments": calls[0]["arguments"]}}]},
        {"role": "tool", "tool_call_id": "call_0", "content": "4242"}]
    evs = stream(st, model_id=mid, messages=hist, tools=[proto.FILE_TOOL])
    assert "".join(e.text for e in evs if e.kind == "text") == "The answer is 4242." and evs[-1].finish_reason == "stop"


def test_invalid_native_tool_arguments_are_flagged_for_the_agent(wapp, st):
    reset(st, loaded=["qwen3.6-35b-a3b"], flags={"qwen3.6-35b-a3b": {"bad_args": True}})
    evs = stream(st, model_id=ids(st)["qwen3.6-35b-a3b"], messages=user_msg("size?"), tools=[proto.FILE_TOOL])
    tc = next(e.tool_call for e in evs if e.kind == "tool_call")
    assert tc["name"] == "get_file_size" and "invalid arguments for get_file_size" in tc["error"] and "path" in tc["error"]


def test_tools_are_refused_for_a_model_without_measured_tool_use(wapp, st):
    reset(st, loaded=["notools-12b"])
    evs = stream(st, model_id=ids(st)["notools-12b"], messages=user_msg("size?"), tools=[proto.FILE_TOOL])
    assert len(evs) == 1 and evs[0].kind == "error" and evs[0].error_kind == "permanent" and not chat_bodies()


def _probe_olmo(st):
    reset(st)
    caps = probe(st, "olmo-json-7b")
    assert caps.tools == "json" and caps.work_ready
    reset(st, loaded=["olmo-json-7b"])


def test_json_fallback_parses_repairs_and_yields_the_same_tool_call_events(wapp, st):
    _probe_olmo(st)
    mid = ids(st)["olmo-json-7b"]
    evs = stream(st, model_id=mid, messages=[{"role": "system", "content": "You are careful."}] +
                 user_msg("How many bytes is the file /data/report.txt?"), tools=[proto.FILE_TOOL])
    tc = [e.tool_call for e in evs if e.kind == "tool_call"]
    assert len(tc) == 1 and tc[0]["id"].startswith("jc_") and tc[0]["name"] == "get_file_size"
    assert json.loads(tc[0]["arguments"]) == {"path": "/data/report.txt"}
    assert evs[-1].finish_reason == "tool_calls" and next(e for e in evs if e.kind == "usage").usage["attempts"] == 2
    assert not [e for e in evs if e.kind == "text"]  # the raw protocol text never reaches the caller
    first, repair = chat_bodies()
    assert "tools" not in first and "tools" not in repair
    assert [m["role"] for m in first["messages"]] == ["system", "user"]  # one merged system message
    assert first["messages"][0]["content"].startswith("You are careful.") and "Reply with exactly ONE JSON object" in first["messages"][0]["content"]
    assert "could not be used" in repair["messages"][-1]["content"]


def test_json_fallback_turns_tool_history_into_plain_turns_and_returns_the_final_answer(wapp, st):
    _probe_olmo(st)
    hist = user_msg("How many bytes is the file /data/report.txt?") + [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "call_9", "type": "function", "function": {
            "name": "get_file_size", "arguments": "{\"path\": \"/data/report.txt\"}"}}]},
        {"role": "tool", "tool_call_id": "call_9", "content": "4242"}]
    evs = stream(st, model_id=ids(st)["olmo-json-7b"], messages=hist, tools=[proto.FILE_TOOL])
    assert [e.text for e in evs if e.kind == "text"] == ["The file has 4242 bytes."] and evs[-1].finish_reason == "stop"
    (body,) = chat_bodies()
    assert [m["role"] for m in body["messages"]] == ["system", "user", "assistant", "user"]
    assert json.loads(body["messages"][2]["content"]) == {"tool": "get_file_size", "args": {"path": "/data/report.txt"}}
    assert body["messages"][3]["content"].startswith("Tool result for get_file_size (call call_9)")


def test_json_fallback_rejects_unknown_tools_after_one_repair(wapp, st):
    _probe_olmo(st)
    fr.FLAGS["olmo-json-7b"]["sloppy"] = False
    evs = stream(st, model_id=ids(st)["olmo-json-7b"], messages=user_msg("unknown-tool-please"), tools=[proto.FILE_TOOL])
    assert evs[-1].kind == "error" and evs[-1].error_kind == "bad_output" and "unknown tool" in evs[-1].text
    assert len(chat_bodies()) == 2 and not [e for e in evs if e.kind == "tool_call"]


def test_response_format_passes_through_and_is_validated_with_one_repair(wapp, st):
    reset(st, loaded=["qwen3.6-35b-a3b"])
    mid = ids(st)["qwen3.6-35b-a3b"]
    rf = {"type": "json_schema", "json_schema": {"name": "city", "schema": proto.CITY_SCHEMA}}
    evs = stream(st, model_id=mid, messages=user_msg("Facts about Paris"), response_format=rf)
    (text,) = [e.text for e in evs if e.kind == "text"]
    assert json.loads(text)["country"] == "France" and chat_bodies()[-1]["response_format"] == rf
    fr.CALLS.clear()
    evs = stream(st, model_id=mid, messages=user_msg("wrongshape Paris"), response_format=rf)
    assert json.loads(next(e.text for e in evs if e.kind == "text"))["is_capital"] is True and len(chat_bodies()) == 2
    assert "could not be used" in chat_bodies()[1]["messages"][-1]["content"]
    fr.CALLS.clear()
    evs = stream(st, model_id=mid, messages=user_msg("alwayswrong Paris"), response_format=rf)
    assert evs[-1].error_kind == "bad_output" and "does not match the requested schema" in evs[-1].text and len(chat_bodies()) == 2


def test_tools_and_a_schema_together(wapp, st):
    """With tools offered, no server-side grammar is set (it would forbid tool calls); the schema goes into the prompt and the
    final answer is validated. In JSON-protocol mode the "final" value itself must match the schema."""
    reset(st, loaded=["qwen3.6-35b-a3b"])
    rf = {"type": "json_schema", "json_schema": {"name": "city", "schema": proto.CITY_SCHEMA}}
    evs = stream(st, model_id=ids(st)["qwen3.6-35b-a3b"], messages=user_msg("size?"), tools=[proto.FILE_TOOL], response_format=rf)
    assert [e.tool_call["name"] for e in evs if e.kind == "tool_call"] == ["get_file_size"]
    body = chat_bodies()[-1]
    assert "response_format" not in body and "rather than call a tool" in body["messages"][0]["content"]
    _probe_olmo(st)
    hist = user_msg("How many bytes is the file /data/report.txt?") + [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {
            "name": "get_file_size", "arguments": "{\"path\": \"/data/report.txt\"}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "4242"}]
    evs = stream(st, model_id=ids(st)["olmo-json-7b"], messages=hist, tools=[proto.FILE_TOOL], response_format=rf)
    # the fake's prose "final" fails the schema; after the repair turn it answers with a (valid) tool call instead
    assert not [e for e in evs if e.kind == "text"] and evs[-1].finish_reason == "tool_calls"
    first, second = chat_bodies()
    assert 'the value of "final" must be one JSON value' in first["messages"][0]["content"]
    assert "does not match the requested JSON schema" in second["messages"][-1]["content"]


@pytest.mark.parametrize("prompt, kind", [("toolong", "context_overflow"), ("busy503", "transient"), ("busy429", "busy")])
def test_router_errors_are_classified(wapp, st, prompt, kind):
    reset(st, loaded=["qwen3.6-35b-a3b"])
    evs = stream(st, model_id=ids(st)["qwen3.6-35b-a3b"], messages=user_msg(prompt))
    assert evs[-1].kind == "error" and evs[-1].error_kind == kind
    assert st.scheduler.model_load(backend_id(st)) == {}


def test_unknown_or_unavailable_models_are_unavailable(wapp, st):
    evs = stream(st, model_id="m_does_not_exist", messages=user_msg("hi"))
    assert evs[-1].error_kind == "unavailable"


def test_classify_maps_every_failure_class():
    c = llm.classify
    assert c(AdapterError("Not enough free memory to start this model", status=503, kind="memory")) == "busy"
    assert c(AdapterError("x", kind="not_found")) == "unavailable" and c(AdapterError("blocked", kind="blocked")) == "unavailable"
    assert c(AdapterError("bad key", kind="auth")) == "permanent" and c(AdapterError("no", kind="unsupported")) == "permanent"
    assert c(AdapterError("stopped", kind="load_failed")) == "transient" and c(AdapterError("t", kind="timeout")) == "transient"
    assert c(AdapterError("Backend returned 400: request (99000 tokens) exceeds the available context size (32768 tokens)")) \
        == "context_overflow"
    assert c(AdapterError("Backend returned 503: Loading model")) == "transient"
    assert c(AdapterError("Backend returned 429: slow down")) == "busy"
    assert c(AdapterError("Backend returned 401: nope")) == "permanent"
    assert c(AdapterError("Backend returned 404: gone")) == "unavailable"
    assert c(AdapterError("Backend returned 422: schema")) == "permanent"
    assert c(AdapterError("The model service stopped answering: reset by peer")) == "transient"
    assert c(QueueFull("full")) == "busy"
    assert set(llm.ERROR_KINDS) == {"transient", "busy", "context_overflow", "unavailable", "bad_output", "permanent"}


def test_cancel_closes_the_stream_at_once(wapp, st):
    reset(st, loaded=["qwen3.6-35b-a3b"])
    mid = ids(st)["qwen3.6-35b-a3b"]

    async def go():
        cancel = asyncio.Event()
        got, t_cancel = [], None
        async for e in llm.get_client(st).stream(model_id=mid, messages=user_msg("slowstream"), cancel=cancel):
            got.append(e)
            if sum(1 for x in got if x.kind == "text") == 3 and t_cancel is None:
                cancel.set()
                t_cancel = time.monotonic()
        return got, time.monotonic() - t_cancel

    evs, after = asyncio.run(go())
    assert evs[-1].kind == "done" and evs[-1].finish_reason == "cancelled" and after < 2.0
    assert sum(1 for e in evs if e.kind == "text") <= 4  # nothing more after the cancel (at most one in flight)
    assert st.scheduler.model_load(backend_id(st)) == {}
    deadline = time.monotonic() + 5
    while fr.CFG["disconnected"] < 1 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert fr.CFG["disconnected"] >= 1 and fr.CFG["streams_open"] == 0  # the router saw the client go away


def test_a_caller_that_stops_reading_also_closes_the_stream(wapp, st):
    reset(st, loaded=["qwen3.6-35b-a3b"])
    mid = ids(st)["qwen3.6-35b-a3b"]

    async def go():
        agen = llm.get_client(st).stream(model_id=mid, messages=user_msg("slowstream"))
        async for e in agen:
            if e.kind == "text":
                break
        await agen.aclose()

    asyncio.run(go())
    assert st.scheduler.model_load(backend_id(st)) == {}
    deadline = time.monotonic() + 5
    while fr.CFG["streams_open"] and time.monotonic() < deadline:
        time.sleep(0.05)
    assert fr.CFG["streams_open"] == 0


def test_per_model_slots_queue_the_client_and_cancel_works_while_waiting(wapp, st):
    reset(st, loaded=["qwen3.6-35b-a3b--long"])  # models.ini: parallel 1
    mid, bid = ids(st)["qwen3.6-35b-a3b--long"], backend_id(st)

    async def go():
        hold = st.scheduler.submit(backend_id=bid, user_id="someone", user_label="Someone", kind="chat", backend_limit=2,
                                   user_limit=1, model_id=mid)
        assert hold.state == "running"
        cancel = asyncio.Event()
        evs = []
        async for e in llm.get_client(st).stream(model_id=mid, messages=user_msg("hi"), cancel=cancel):
            evs.append(e)
            if e.kind == "status":
                assert st.scheduler.describe_wait(st.scheduler.backends[bid].waiting[0])["reason"] == "model_busy"
                cancel.set()
        hold.release()
        return evs

    evs = asyncio.run(go())
    assert evs[0].kind == "status" and "Waiting for a free model slot" in evs[0].text
    assert evs[-1].finish_reason == "cancelled" and not chat_bodies()
    assert st.scheduler.model_load(bid) == {}


def test_per_model_slots_run_the_waiting_call_when_the_slot_frees(wapp, st):
    reset(st, loaded=["qwen3.6-35b-a3b--long"])
    mid, bid = ids(st)["qwen3.6-35b-a3b--long"], backend_id(st)

    async def go():
        hold = st.scheduler.submit(backend_id=bid, user_id="someone", user_label="Someone", kind="chat", backend_limit=2,
                                   user_limit=1, model_id=mid)
        evs = []
        async for e in llm.get_client(st).stream(model_id=mid, messages=user_msg("Reply with exactly one word: PONG")):
            evs.append(e)
            if e.kind == "status" and hold.state == "running":
                asyncio.get_running_loop().call_later(0.2, hold.release)
        return evs

    evs = asyncio.run(go())
    assert evs[0].kind == "status" and "".join(e.text for e in evs if e.kind == "text") == "PONG" and evs[-1].kind == "done"


# =========================================================================================================================
# Adapter pass-through (backwards compatible)
# =========================================================================================================================

def test_llamacpp_tools_gate_accepts_the_registry_but_not_strangers(router_url, spark):
    fr.reset(loaded=["qwen3-coder-next"])
    ad = LlamaCppAdapter(router_url, fr.KEY, {})

    async def go(params):
        return [e async for e in ad.chat_stream("qwen3-coder-next", user_msg("size?"), params)]

    with pytest.raises(AdapterError) as e:
        asyncio.run(go({"tools": [proto.FILE_TOOL]}))  # Chat's rule is unchanged: not in models.verified.json -> refused
    assert e.value.kind == "unsupported" and not chat_bodies()
    evs = asyncio.run(go({"tools": [proto.FILE_TOOL], "tools_gate": "registry", "parallel_tool_calls": False,
                          "response_format": {"type": "json_object"}}))
    assert evs[-2]["type"] == "tool_calls" and evs[-2]["calls"][0]["name"] == "get_file_size"
    body = chat_bodies()[-1]
    assert body["parallel_tool_calls"] is False and body["response_format"] == {"type": "json_object"}
    assert "tools_gate" not in body


def test_openai_compat_forwards_tools_and_yields_tool_calls(router_url, spark):
    fr.reset(loaded=["qwen3.6-35b-a3b"])
    ad = OpenAICompatAdapter(router_url, fr.KEY, {})

    async def go(params):
        return [e async for e in ad.chat_stream("qwen3.6-35b-a3b", user_msg("size?"), params)]

    evs = asyncio.run(go({"tools": [proto.FILE_TOOL], "tool_choice": "auto"}))
    tc = next(e for e in evs if e["type"] == "tool_calls")
    assert tc["calls"] == [{"id": "call_0", "name": "get_file_size", "arguments": json.dumps({"path": "/data/report.txt"})}]
    assert evs[-1]["type"] == "done"
    body = chat_bodies()[-1]
    assert body["tools"] == [proto.FILE_TOOL] and body["tool_choice"] == "auto"
    asyncio.run(go({"max_tokens": 10}))  # Chat's request is unchanged: no tool keys at all
    assert not {"tools", "tool_choice", "response_format", "parallel_tool_calls"} & set(chat_bodies()[-1])


# =========================================================================================================================
# Probing (admission, unload of what it loaded, cache + fingerprint, stale results)
# =========================================================================================================================

def test_probe_refuses_honestly_and_loads_nothing(wapp, st, spark):
    with pytest.raises(modelcaps.ProbeError) as e:
        probe(st, "qwen3-coder-next", allow_load=False)
    assert e.value.code == "not_loaded"
    meminfo(spark.mem, 60 * GIB)
    with pytest.raises(modelcaps.ProbeError) as e:
        probe(st, "qwen3-coder-next")  # 48.5 GiB + 16 GiB kept free > 60 GiB
    assert e.value.code == "memory" and "48.5 GiB" in e.value.message and "60.0 GiB" in e.value.message
    meminfo(spark.mem, 100 * GIB)
    with pytest.raises(modelcaps.ProbeError) as e:
        probe(st, "tiny-1b")
    assert e.value.code == "memory" and "unknown" in e.value.message
    reset(st, loaded=["qwen3.6-35b-a3b", "gemma-4-26b-a4b", "qwen3-4b-instruct-2507"])
    with pytest.raises(modelcaps.ProbeError) as e:
        probe(st, "qwen3-coder-next")  # the router is full: a load would evict someone's model
    assert e.value.code == "busy"
    assert not model_calls("load", "unload", "chat")
    with st.db.session() as s:
        assert s.execute(select(WkModelProbe)).first() is None


def test_probe_loads_measures_unloads_and_the_result_drives_the_registry(wapp, st, spark):
    caps = probe(st, "qwen3-coder-next", created_by="test-admin")
    assert caps.tools == "native" and caps.structured is True and caps.work_ready
    ev = caps.evidence
    assert ev["tools"]["source"] == "probe" and ev["tools"]["parallel_calls"] is True and ev["probe"]["fresh"] is True
    assert ev["structured"] == {"source": "probe", "value": True} and ev["retention"] == {"value": True, "source": "probe"}
    assert model_calls("load", "unload") == [("load", {"model": "qwen3-coder-next"}), ("unload", {"model": "qwen3-coder-next"})]
    assert fr.STATE["qwen3-coder-next"]["state"] == "unloaded"
    with st.db.session() as s:
        row = s.execute(select(WkModelProbe)).scalar_one()
        assert row.fingerprint == proto.fingerprint("qwen3-coder-next", 131072, 2, fr.BUILD) and row.source == "probe"
        assert (row.ctx_size, row.parallel, row.build, row.verdict, row.created_by) == (131072, 2, fr.BUILD, "native", "test-admin")
        assert set(row.results["tests"]) == {n for n, _ in proto.TESTS} and row.results["unloaded_after"] is True
    # Work may now offer tools to it: the router adapter accepts the registry's evidence
    reset(st, loaded=["qwen3-coder-next"])
    evs = stream(st, model_id=ids(st)["qwen3-coder-next"], messages=user_msg("size?"), tools=[proto.FILE_TOOL])
    assert [e.tool_call["name"] for e in evs if e.kind == "tool_call"] == ["get_file_size"]
    assert choose(st, "coding", need={"structured"}) == "qwen3-coder-next"
    # the operator changes the window: the result is stale, tool use is still claimed (with a note), structured is not
    (spark.dir / "models.ini").write_text(INI.replace("[qwen3-coder-next]\nmodel = /secret/models/coder.gguf\nctx-size = 131072",
                                                      "[qwen3-coder-next]\nmodel = /secret/models/coder.gguf\nctx-size = 65536"))
    clear_caches(st)
    c = info(st, "qwen3-coder-next").caps
    assert c.context == 32768 and c.tools == "native" and c.evidence["tools"]["source"] == "probe (stale)"
    assert c.structured is False and c.evidence["probe"]["fresh"] is False
    assert any("older configuration" in x for x in c.limitations)


def test_probe_of_a_loaded_model_leaves_it_loaded(wapp, st):
    reset(st, loaded=["qwen3-4b-instruct-2507"])
    caps = probe(st, "qwen3-4b-instruct-2507", allow_load=False)
    assert caps.tools == "native" and caps.evidence["tools"]["parallel_calls"] is False  # the fake makes one call at a time
    assert not model_calls("load", "unload") and fr.STATE["qwen3-4b-instruct-2507"]["state"] == "loaded"
    assert choose(st, "subagent", need={"parallel_tools"}) != "qwen3-4b-instruct-2507"


def test_json_fallback_is_claimed_only_from_a_probe(wapp, st):
    assert info(st, "olmo-json-7b").caps.tools == "none"
    _probe_olmo(st)
    c = info(st, "olmo-json-7b").caps
    assert c.tools == "json" and c.evidence["probe"]["verdict"] == "json_fallback" and c.structured is False
    assert any("JSON fallback" in x for x in c.limitations)
    assert choose(st, "subagent", pool=[ids(st)["olmo-json-7b"]]) == "olmo-json-7b"
    assert choose(st, "subagent", pool=[ids(st)["olmo-json-7b"]], need={"native_tools"}) is None


# =========================================================================================================================
# The Spark probe script (Deliverable D), run against the same fake router, and importing its output
# =========================================================================================================================

def _script():
    path = Path(__file__).resolve().parents[2] / "scripts" / "spark" / "work2_probe.py"
    spec = importlib.util.spec_from_file_location("work2_probe_script", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_script(W, router_url, spark, tmp_path, models, *extra):
    key = tmp_path / "work.key"
    key.write_text(fr.KEY + "\n")
    key.chmod(0o600)
    out = tmp_path / "probe.json"
    argv = [a for m in models for a in ("--model", m)] + ["--router", router_url.removesuffix("/v1"), "--key-file", str(key),
                                                          "--spark-llm-dir", str(spark.dir), "--out", str(out), *extra]
    assert W.main(argv) == 0
    return {r["real_id"]: r for r in json.loads(out.read_text())["results"]}, out


def test_script_probes_a_loaded_model_and_never_unloads_it(router_url, spark, tmp_path, capsys):
    W = _script()
    fr.reset(loaded=["qwen3-4b-instruct-2507"])
    res, out = _run_script(W, router_url, spark, tmp_path, ["qwen3-4b-instruct-2507", "qwen3-coder-next"], "--json")
    small = res["qwen3-4b-instruct-2507"]
    assert small["battery"]["summary"]["verdict"] == "native" and small["loaded_by_probe"] is False and small["not_probed"] is None
    assert small["fingerprint"] == proto.fingerprint("qwen3-4b-instruct-2507", 65536, 2, fr.BUILD) and small["n_ctx"] == 32768
    assert res["qwen3-coder-next"]["not_probed"].startswith("not loaded") and res["qwen3-coder-next"]["battery"] is None
    assert not model_calls("load", "unload") and fr.STATE["qwen3-4b-instruct-2507"]["state"] == "loaded"
    printed = capsys.readouterr().out
    assert fr.KEY not in printed and fr.KEY not in out.read_text() and json.loads(printed)["router_build"] == fr.BUILD


def test_script_states_is_read_only(router_url, spark, tmp_path, capsys):
    W = _script()
    fr.reset(loaded=["gemma-4-26b-a4b"])
    key = tmp_path / "work.key"
    key.write_text(fr.KEY)
    assert W.main(["--states", "--router", router_url, "--key-file", str(key)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["held"] == ["gemma-4-26b-a4b"] and out["max_instances"] == 3 and out["states"]["qwen3-4b-instruct-2507"] == "unloaded"
    assert not model_calls("load", "unload", "chat")


def test_script_admission_spark_control_and_memory(router_url, spark, tmp_path, monkeypatch):
    W = _script()
    fr.reset()
    monkeypatch.setattr(W, "spark_control_status", lambda: (False, "Spark Control reports a stop/block: Fully Stopped: x"))
    monkeypatch.setattr(W, "mem_available_gib", lambda: 100.0)
    res, _ = _run_script(W, router_url, spark, tmp_path, ["qwen3-coder-next"], "--allow-load")
    assert res["qwen3-coder-next"]["not_probed"].startswith("Spark Control:")
    monkeypatch.setattr(W, "spark_control_status", lambda: (True, "MemAvailable 40 GB Spark Control: running"))
    monkeypatch.setattr(W, "mem_available_gib", lambda: 40.0)
    res, _ = _run_script(W, router_url, spark, tmp_path, ["qwen3-coder-next", "tiny-1b"], "--allow-load")
    assert res["qwen3-coder-next"]["not_probed"] == "not probed (memory: 40.0 GiB available, needs 48.5 + 16 GiB)"
    assert "memory need unknown" in res["tiny-1b"]["not_probed"]
    monkeypatch.setattr(W, "mem_available_gib", lambda: 48.0)  # 29.6 + 16 fits, but the measured peak 31.0 + 12 floor too
    prof = json.loads((spark.dir / "profiles.json").read_text())
    prof["models"]["qwen3.6-35b-a3b"]["profiles"]["base"]["mem_peak_gib"] = 40.0  # plausible (1.4x): 40 + 12 > 48
    (spark.dir / "profiles.json").write_text(json.dumps(prof))
    res, _ = _run_script(W, router_url, spark, tmp_path, ["qwen3.6-35b-a3b"], "--allow-load")
    assert "measured load peak 40.0 GiB" in res["qwen3.6-35b-a3b"]["not_probed"]
    fr.reset(loaded=["qwen3.6-35b-a3b", "gemma-4-26b-a4b", "qwen3-4b-instruct-2507"])
    monkeypatch.setattr(W, "mem_available_gib", lambda: 110.0)
    res, _ = _run_script(W, router_url, spark, tmp_path, ["qwen3-coder-next"], "--allow-load")
    assert "evict" in res["qwen3-coder-next"]["not_probed"]
    assert not model_calls("load", "unload")


def test_script_ignores_an_implausible_peak_but_guards_the_load(router_url, spark, tmp_path, monkeypatch):
    W = _script()
    fr.reset()
    prof = json.loads((spark.dir / "profiles.json").read_text())
    prof["models"]["qwen3.6-35b-a3b"]["profiles"]["base"]["mem_peak_gib"] = 84.35  # 2.8x the resident size: an artifact
    (spark.dir / "profiles.json").write_text(json.dumps(prof))
    monkeypatch.setattr(W, "spark_control_status", lambda: (True, "Spark Control: running"))
    monkeypatch.setattr(W, "mem_available_gib", lambda: 53.0)
    res, _ = _run_script(W, router_url, spark, tmp_path, ["qwen3.6-35b-a3b"], "--allow-load")
    r = res["qwen3.6-35b-a3b"]
    assert r["not_probed"] is None and "ignored as implausible" in r["memory"]["peak_note"]
    assert r["battery"]["summary"]["verdict"] == "native" and r["unloaded_after"] is True


def test_script_watchdog_unloads_when_memory_runs_low(router_url, spark, tmp_path, monkeypatch):
    W = _script()
    fr.reset()
    fr.CFG["load_delay"] = 1.5
    readings = iter([100.0])
    monkeypatch.setattr(W, "spark_control_status", lambda: (True, "Spark Control: running"))
    monkeypatch.setattr(W, "mem_available_gib", lambda: next(readings, 5.0))  # admission sees 100 GiB, then the load "eats" it
    res, _ = _run_script(W, router_url, spark, tmp_path, ["qwen3-coder-next"], "--allow-load")
    r = res["qwen3-coder-next"]
    assert "floor" in r["not_probed"] and r["battery"] is None and r["loaded_by_probe"] is True
    assert ("unload", {"model": "qwen3-coder-next"}) in fr.CALLS and fr.STATE["qwen3-coder-next"]["state"] == "unloaded"


def test_script_output_imports_into_the_registry_with_matching_fingerprints(wapp, st, router_url, spark, tmp_path, monkeypatch):
    W = _script()
    reset(st)
    monkeypatch.setattr(W, "spark_control_status", lambda: (True, "Spark Control: running"))
    monkeypatch.setattr(W, "mem_available_gib", lambda: 100.0)
    res, out = _run_script(W, router_url, spark, tmp_path, ["qwen3-coder-next", "tiny-1b", "no-such-model"], "--allow-load")
    assert res["qwen3-coder-next"]["loaded_by_probe"] is True and res["qwen3-coder-next"]["unloaded_after"] is True
    assert model_calls("load", "unload") == [("load", {"model": "qwen3-coder-next"}), ("unload", {"model": "qwen3-coder-next"})]
    reset(st)
    with st.db.session() as s:
        summary = modelcaps.import_probe_results(st, s, out, created_by="operator")
    assert summary["imported"] == 1 and summary["unknown_ids"] == []
    assert {x["id"] for x in summary["not_probed"]} == {"tiny-1b", "no-such-model"}
    c = info(st, "qwen3-coder-next").caps
    assert c.tools == "native" and c.evidence["probe"] == {"date": c.evidence["probe"]["date"], "verdict": "native",
                                                           "source": "import", "fresh": True}
    with st.db.session() as s:
        again = modelcaps.import_probe_results(st, s, out)
    assert again["imported"] == 0 and again["skipped"] == 1


def test_import_rejects_files_that_are_not_probe_results(wapp, st, tmp_path):
    p = tmp_path / "x.json"
    p.write_text(json.dumps({"hello": 1}))
    with st.db.session() as s, pytest.raises(ValueError):
        modelcaps.import_probe_results(st, s, p)


# =========================================================================================================================
# The protocol helpers the client and the script share
# =========================================================================================================================

def test_validator_and_json_action_parser():
    schema = proto.CITY_SCHEMA
    assert proto.validate(schema, {"city": "Paris", "country": "France", "population_millions": 2.1, "is_capital": True}) is None
    assert "population_millions" in proto.validate(schema, {"city": "Paris", "country": "France", "is_capital": True})
    assert proto.validate(schema, {"city": "P", "country": "F", "population_millions": "2", "is_capital": True})
    assert proto.validate(schema, {"city": "P", "country": "F", "population_millions": 2, "is_capital": True, "x": 1})
    act, why = proto.parse_json_action('<think>hmm</think>```json\n{"tool": "get_file_size", "args": {"path": "/a"}}\n```')
    assert act == {"tool": "get_file_size", "args": {"path": "/a"}} and why == ""
    act, _ = proto.parse_json_action('{"tool": "get_file_size", "args": {"path": "/a"}')  # cut off: brackets closed
    assert act["args"] == {"path": "/a"}
    assert proto.parse_json_action("no json here")[0] is None
    idx = proto.tool_index([proto.FILE_TOOL])
    assert proto.check_action({"tool": "rm", "args": {}}, idx)[2].startswith("unknown tool")
    assert proto.check_action({"tool_calls": [{"tool": "get_file_size", "args": {"path": "/a"}}]}, idx)[0] == [("get_file_size", {"path": "/a"})]
    assert proto.check_action({"final": "done"}, idx) == (None, "done", "")
    assert proto.fingerprint("m", 1, 2, "b") != proto.fingerprint("m", 1, 2, "c")


def test_concurrency_reads_one_slot_as_serial_and_two_as_parallel():
    assert proto._overlapped([3.6, 3.7]) is True
    assert proto._overlapped([2.1, 3.9]) is False  # the second waited for the first: one slot
    assert proto._concurrent_overlapped({"wall_s": 3.83, "sum_s": 5.98}) is False  # a battery-1 record, re-read
    assert proto._concurrent_overlapped({"wall_s": 3.66, "sum_s": 7.31}) is True
    tests = {"stream_basic": {"ok": True, "seconds": 1.0}, "tool_single": {"ok": True}, "multi_turn": {"ok": True},
             "concurrent": {"ok": True, "wall_s": 3.83, "sum_s": 5.98, "overlapped": True}}
    assert proto.summarize(tests)["concurrent_overlapped"] is False and proto.summarize(tests)["verdict"] == "native"


def test_the_recorded_spark_probe_file_imports(wapp, st):
    """docs/work2/model-probes-2026-11-30.json is the real result of the Spark run; it must import as recorded."""
    path = Path(__file__).resolve().parents[2] / "docs" / "work2" / "model-probes-2026-11-30.json"
    data = json.loads(path.read_text())
    reset(st)
    fr.CFG["build"] = data["router_build"]  # the same router build, so the rows count as current for matching windows
    with st.db.session() as s:
        summary = modelcaps.import_probe_results(st, s, path, created_by="operator")
    # 4 rows: the agent model is not in this test catalogue; its row is kept (and reported) for when it is added
    assert summary["imported"] == 4 and summary["unknown_ids"] == ["qwen3.8-27b-agent"]
    assert {x["id"] for x in summary["not_probed"]} == {"qwen3-coder-next", "gpt-oss-120b", "yaob-n10k-c4b", "yaob-n119m-c4b"}
    q = info(st, "qwen3.6-35b-a3b").caps
    assert q.tools == "native" and q.structured is True and q.reasoning is True and q.evidence["probe"]["fresh"] is True
    assert q.evidence["reasoning"]["source"] == "probe"  # measured, although models.json said otherwise
    with st.db.session() as s:
        rows = {r.real_id: r for r in s.execute(select(WkModelProbe)).scalars()}
    assert rows["qwen3.6-35b-a3b"].results["summary"]["concurrent_overlapped"] is True


def test_yaob_models_never_claim_native_tools(app, st):
    """The Yaob adapter does not forward tools: even a probe row saying "native" becomes the JSON fallback (when that was
    validated) or nothing. The runtime is down here (closed port, no systemd unit), so the state is honest too."""
    with st.db.session() as s:
        b = Backend(name="Yaob (test)", adapter="yaob", base_url=f"http://127.0.0.1:{_free_port()}/v1", options={})
        s.add(b)
        s.flush()
        m = Model(backend_id=b.id, real_id="yaob-n119m-c4b", alias="Yaob N119M-C4B", enabled=True, capabilities=["chat"],
                  meta={"context": 32768})
        s.add(m)
        s.flush()
        row = WkModelProbe(backend_id=b.id, model_id=m.id, real_id=m.real_id, fingerprint=proto.fingerprint(m.real_id, 32768, 1, ""),
                           ctx_size=32768, parallel=1, verdict="native",
                           results={"summary": {"verdict": "native", "tools": "native", "json_action": False, "multi_turn": True}})
        s.add(row)
        s.commit()
        mid, rid = m.id, row.id
    with st.db.session() as s:
        i = modelcaps.info_for(st, s, mid)
    assert i.backend_kind == "yaob" and i.state == "unavailable" and i.caps.tools == "none" and not i.caps.work_ready
    assert any("does not forward tools" in x for x in i.caps.limitations)
    with st.db.session() as s:
        r = s.get(WkModelProbe, rid)
        r.results = {"summary": {"verdict": "native", "tools": "native", "json_action": True, "multi_turn": True}}
        s.commit()
    with st.db.session() as s:
        assert modelcaps.info_for(st, s, mid).caps.tools == "json"
