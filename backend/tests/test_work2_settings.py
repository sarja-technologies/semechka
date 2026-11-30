"""The model and reasoning shown on the Work composer (GET /models/auto) match what a run really chooses: the same
runs.choose_model a run calls, on the fake llama.cpp router with models that can be used (the wapp fixture). Reading changes
nothing: no model is loaded, no choice is saved."""
from semechka.work import deps2, runs
from semechka.work import settings as wsettings
from semechka.work.models import WorkConversation

from .test_work2_models import principal, reset, router_url, spark, wapp  # noqa: F401  (fixtures and helpers)
from .test_work2_profiles import enable_work

BASE = "/api/work/v2"


def run_choice(st, cid: str) -> str:
    """The model a new run of this conversation would use (the lead's choice, as runs.new_run makes it)."""
    with st.db.session() as s:
        conv = s.get(WorkConversation, cid)
        return runs.choose_model(st, s, principal(s), "lead", conv).id


def usable_models(api) -> list[str]:
    """Catalogue ids of the models this fixture can run Work with (work-ready), in the listing's order."""
    body = api.get(f"{BASE}/models").json()
    out = [m["id"] for m in (body if isinstance(body, list) else body["models"]) if m.get("work_ready")]
    assert len(out) >= 3, out
    return out


def setting(api, prof: str, pj: str | None = None, **q) -> dict:
    params = {"profile_id": prof, **({"project_id": pj} if pj else {}), **q}
    r = api.get(f"{BASE}/models/auto", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_the_setting_is_the_model_a_run_chooses_at_every_level(wapp, st):
    enable_work(wapp)
    qwen, proj_m, conv_m = usable_models(wapp)[:3]
    m = {"profile": qwen, "project": proj_m, "conversation": conv_m}
    prof = wapp.post(f"{BASE}/profiles", json={"name": "Order", "model_prefs": {"orchestrator": m["profile"]}}).json()
    pj = wapp.post(f"{BASE}/profiles/{prof['id']}/projects", json={"name": "Order project", "model_prefs": {"orchestrator": m["project"]}}).json()
    cid = wapp.post(f"{BASE}/conversations", json={"profile_id": prof["id"], "project_id": pj["id"], "title": "order"}).json()["id"]
    before = wapp.get(f"{BASE}/conversations/{cid}").json()

    # nothing chosen in the conversation: the project's choice wins over the profile's
    r = setting(wapp, prof["id"], pj["id"])
    assert r["setting"]["from"] == "project" and r["setting"]["model"]["id"] == m["project"]
    assert run_choice(st, cid) == m["project"]

    # the conversation's own choice wins over both
    r = setting(wapp, prof["id"], pj["id"], model=m["conversation"])
    assert r["setting"]["from"] == "conversation" and r["setting"]["model"]["id"] == m["conversation"]
    wapp.patch(f"{BASE}/conversations/{cid}", json={"model_overrides": {"orchestrator": m["conversation"]}})
    assert run_choice(st, cid) == m["conversation"]

    # a conversation choice that cannot be used: the automatic pick, as the run makes it (not the project's choice)
    gone = "m_not_in_catalogue"
    r = setting(wapp, prof["id"], pj["id"], model=gone)
    assert r["setting"]["from"] == "automatic" and r["setting"]["unusable"] == {"from": "conversation", "id": gone}
    assert r["setting"]["model"]["id"] == r["id"]
    wapp.patch(f"{BASE}/conversations/{cid}", json={"model_overrides": {"orchestrator": gone}})
    assert run_choice(st, cid) == r["id"]

    # no choice in the conversation, the project's cannot be used: automatic, not the profile's
    wapp.patch(f"{BASE}/conversations/{cid}", json={"model_overrides": {}})
    wapp.patch(f"{BASE}/projects/{pj['id']}", json={"model_prefs": {"orchestrator": gone}})
    r = setting(wapp, prof["id"], pj["id"])
    assert r["setting"]["from"] == "automatic" and r["setting"]["unusable"] == {"from": "project", "id": gone}
    assert run_choice(st, cid) == r["id"]

    # the project has no choice: the profile's
    wapp.patch(f"{BASE}/projects/{pj['id']}", json={"model_prefs": {}})
    r = setting(wapp, prof["id"], pj["id"])
    assert r["setting"]["from"] == "profile" and r["setting"]["model"]["id"] == m["profile"]
    assert run_choice(st, cid) == m["profile"]

    # reading changed nothing
    after = wapp.get(f"{BASE}/conversations/{cid}").json()
    assert after["model_overrides"] == {} and after["profile_id"] == before["profile_id"]


def test_reasoning_is_the_run_chain_fitted_to_the_model_and_its_measured_default(wapp, st):
    enable_work(wapp)
    qwen = usable_models(wapp)[0]
    prof = wapp.post(f"{BASE}/profiles", json={"name": "Reasoning", "model_prefs": {"orchestrator": qwen, "reasoning": "high"}}).json()
    r = setting(wapp, prof["id"])
    assert r["setting"]["reasoning"]["from"] == "profile"
    with st.db.session() as s:
        info = deps2.modelcaps(st).get_model(st, s, principal(s), r["setting"]["model"]["id"])
    levels = list(info.caps.reasoning_levels)
    assert r["setting"]["reasoning"]["levels"] == levels
    assert r["setting"]["reasoning"]["value"] == runs.fit_reasoning("high", levels)
    # the default is reported only from a probe measurement, never from the name or a configured flag
    assert r["setting"]["reasoning"]["default"] == wsettings.reasoning_default(info)
    if (info.caps.evidence.get("reasoning") or {}).get("source") != "probe":
        assert r["setting"]["reasoning"]["default"] is None
    # the conversation's own "model's own setting" stops the chain at the conversation
    r = setting(wapp, prof["id"], reasoning="default")
    assert r["setting"]["reasoning"] == {"value": None, "from": "conversation", "levels": levels, "default": r["setting"]["reasoning"]["default"]}
