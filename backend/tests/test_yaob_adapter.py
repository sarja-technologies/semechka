from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from semechka.adapters import REGISTRY, AdapterError, make
from semechka.adapters.yaob_adapter import YaobAdapter, _extract_components


def test_yaob_adapter_registered():
    assert "yaob" in REGISTRY
    ad = make("yaob", "http://127.0.0.1:8843/v1", "secret", {"systemd_unit": "yaob-mpn14b.service"})
    assert isinstance(ad, YaobAdapter)
    assert ad.manifest.model_load is True
    assert ad.manifest.model_unload is True
    assert ad.root == "http://127.0.0.1:8843"
    assert ad.v1 == "http://127.0.0.1:8843/v1"


def test_extract_components_verifies_mpn_never_bypasses():
    # Core + encoder loaded, but MPN missing -> NOT ready for yaob-n119m-c4b
    st = {"core": {"loaded": True}, "encoder": {"loaded": True}, "mpn": {"loaded": True, "origin": False}, "loading": False}
    c = _extract_components(st, "yaob-n119m-c4b")
    assert c["core"] is True
    assert c["encoder"] is True
    assert c["mpn"] is False
    assert c["ready"] is False

    # Core + encoder + Origin MPN healthy -> ready
    st_ok = {
        "core": {"loaded": True},
        "encoder": {"loaded": True},
        "mpn": {"loaded": True, "origin": True, "origin_health": {"ok": True}},
        "loading": False,
    }
    c_ok = _extract_components(st_ok, "yaob-n119m-c4b")
    assert c_ok["ready"] is True
    assert c_ok["mpn"] is True

    # Core unloaded -> not ready
    st_unloaded = {"core": {"loaded": False}, "encoder": {"loaded": False}, "mpn": {"loaded": True, "origin": True}, "loading": False}
    c_un = _extract_components(st_unloaded, "yaob-n119m-c4b")
    assert c_un["ready"] is False


@pytest.mark.asyncio
async def test_ensure_ready_auto_starts_and_loads_from_cold(tmp_path: Path):
    manifest = tmp_path / "MANIFEST.json"
    manifest.write_text(json.dumps({"name": "Yaob-Origin", "version": "0.3.7", "core": {"name": "Qwen3.5-4B", "quantization": "Q8_0"}}))
    ad = YaobAdapter("http://127.0.0.1:8843/v1", "key", {
        "systemd_unit": "yaob-mpn14b.service",
        "manifest_path": str(manifest),
        "admission": False,
    })

    # Simulate: 1st probe unreachable -> start_backend -> unloaded -> trigger_load -> loading -> ready + health 200
    statuses = [
        None,  # fast path
        None,  # inside lock
        {"core": {"loaded": False}, "encoder": {"loaded": False}, "mpn": {"loaded": True, "origin": True}, "loading": True},
        {"core": {"loaded": True}, "encoder": {"loaded": True}, "mpn": {"loaded": True, "origin": True, "origin_health": {"ok": True}}, "loading": False},
    ]
    start_st = {"core": {"loaded": False}, "encoder": {"loaded": False}, "mpn": {"loaded": True, "origin": True}, "loading": False}

    async def fake_fetch(timeout=4.0):
        return statuses.pop(0)

    ad._fetch_status = fake_fetch  # type: ignore[method-assign]
    ad._start_backend = AsyncMock(return_value=start_st)  # type: ignore[method-assign]
    ad._trigger_load = AsyncMock()  # type: ignore[method-assign]
    ad._health_ok = AsyncMock(return_value=True)  # type: ignore[method-assign]

    with patch("semechka.adapters.yaob_adapter.POLL_SECONDS", 0.01):
        events = [ev async for ev in ad.ensure_ready("yaob-n119m-c4b")]

    ad._start_backend.assert_awaited_once()
    ad._trigger_load.assert_awaited_once()
    assert any(ev.get("phase") == "starting_backend" for ev in events)
    assert any(ev.get("phase") == "loading_core" for ev in events)


@pytest.mark.asyncio
async def test_ensure_ready_refuses_mpn_bypass():
    ad = YaobAdapter("http://127.0.0.1:8843/v1", "key", {"admission": False})
    bad_mpn = {
        "core": {"loaded": True},
        "encoder": {"loaded": True},
        "mpn": {"loaded": True, "origin": True, "origin_health": {"ok": False}},
        "loading": False,
    }
    ad._fetch_status = AsyncMock(return_value=bad_mpn)  # type: ignore[method-assign]
    ad._trigger_load = AsyncMock()  # type: ignore[method-assign]
    ad._health_ok = AsyncMock(return_value=False)  # type: ignore[method-assign]

    with patch("semechka.adapters.yaob_adapter.POLL_SECONDS", 0.01):
        with pytest.raises(AdapterError) as exc:
            async for _ in ad.ensure_ready("yaob-n119m-c4b"):
                pass
    assert "MPN" in str(exc.value)


def test_select_canonical_release_offers_only_the_two_official_products():
    from semechka.adapters import yaob

    # N119M-C4B server: its own official id, a hidden legacy alias, internal variants, and the retired N10K id
    rows_n119 = [
        {"id": "yaob-n119m-c4b", "name": "Yaob N119M-C4B", "yaob": {"display_name": "Yaob N119M-C4B"}},
        {"id": "yaob-origin", "name": "Yaob Origin N119M", "yaob": {"display_name": "Yaob Origin N119M"}},
        {"id": "yaob-origin-core", "name": "Yaob Origin N119M, core only"},
        {"id": "yaob-origin-rag", "name": "Yaob Origin N119M, ordinary retrieval"},
        {"id": "yaob-n10k", "name": "Yaob N10K"},
    ]
    chosen, legacy = yaob.select_canonical_release(rows_n119, primary_model="yaob-n119m-c4b")
    assert chosen is not None and chosen["id"] == "yaob-n119m-c4b"
    assert yaob.official_id(chosen["id"]) == "yaob-n119m-c4b"
    assert "yaob-origin" in legacy and "yaob-c4b-mpn14b" in legacy and "yaob-n119m-c4b" not in legacy

    # N10K-C4B server (8842): the old runtime id is still accepted, the retired N10K id never is
    rows_n10 = [
        {"id": "yaob-c4b-n10k", "name": "Yaob Next (N10K-C4B)"},
        {"id": "yaob-c4b-n10k-core", "name": "Yaob Next (N10K-C4B), core only"},
        {"id": "yaob-c4b-n10k-retrieval", "name": "Yaob Next (N10K-C4B), ordinary retrieval"},
    ]
    chosen_n, legacy_n = yaob.select_canonical_release(rows_n10, primary_model="yaob-n10k-c4b", status={"model": "yaob-c4b-n10k"})
    assert chosen_n is not None and chosen_n["id"] == "yaob-c4b-n10k"
    assert yaob.official_id(chosen_n["id"]) == "yaob-n10k-c4b" and "yaob-c4b-n10k-core" not in legacy_n

    # the retired original N10K and its variants: nothing is offered, not even by status
    retired = [{"id": "yaob-n10k", "name": "Yaob N10K"}, {"id": "yaob-n10k-retrieval", "name": "Yaob N10K (retrieval only)"}]
    assert yaob.select_canonical_release(retired, status={"model": "yaob-n10k"}) == (None, [])
    assert yaob.official_id("yaob-n10k") is None and yaob.RETIRED_IDS == {"yaob-n10k": "yaob-n10k-c4b"}
    # exact matching: the new id is a superstring of the retired one and must not be confused with it
    assert yaob.official_id("yaob-n10k-c4b") == "yaob-n10k-c4b" and yaob.official_id("yaob-n10k-c4b-retrieval") is None

    assert yaob.is_internal_variant("yaob-origin-core", "Yaob Origin N119M, core only")
    assert yaob.is_internal_variant("yaob-origin-rag", "Yaob Origin N119M, ordinary retrieval")
    assert yaob.is_internal_variant("yaob-n10k-retrieval", "Yaob N10K (retrieval only)")
    assert not yaob.is_internal_variant("yaob-n119m-c4b", "Yaob N119M-C4B")
    assert not yaob.is_internal_variant("yaob-n10k-c4b", "Yaob N10K-C4B")


def test_reconcile_yaob_catalogue_deduplicates_and_preserves_history(owner, app):
    from semechka import backends_svc, services
    from semechka.models import Backend, Conversation, Message, Model, ModelGrant, User

    st = app.state.sem
    with st.db.session() as s:
        b = Backend(name="Yaob N119M-C4B Test", adapter="yaob", base_url="http://127.0.0.1:18843/v1", enabled=True, options={})
        s.add(b)
        s.flush()
        canon = Model(backend_id=b.id, real_id="yaob-n119m-c4b", alias="Yaob N119M-C4B", enabled=True, available=True, capabilities=["chat"], meta={"yaob": True})
        dup = Model(backend_id=b.id, real_id="yaob-origin", alias="yaob-origin", enabled=False, available=True, capabilities=["chat"], meta={"yaob": True})
        core = Model(backend_id=b.id, real_id="yaob-origin-core", alias="Yaob N119M-C4B, core only", enabled=False, available=True, capabilities=["chat"], meta={"yaob": True})
        rag = Model(backend_id=b.id, real_id="yaob-origin-rag", alias="Yaob N119M-C4B, ordinary retrieval", enabled=False, available=True, capabilities=["chat"], meta={"yaob": True})
        s.add_all([canon, dup, core, rag])
        s.flush()
        cid_canon, cid_dup, cid_core, cid_rag = canon.id, dup.id, core.id, rag.id
        s.add(ModelGrant(model_id=cid_canon, subject_type="role", subject_id="owner", effect="allow"))
        uid = s.query(User.id).first()[0]
        conv = Conversation(user_id=uid, model_id=cid_canon, title_enc=b"x")
        s.add(conv)
        s.flush()
        s.add(Message(conversation_id=conv.id, role="assistant", model_id=cid_core, content_enc=b"x"))
        s.commit()

    with st.db.session() as s:
        res = backends_svc.reconcile_yaob_catalogue(s)
        s.commit()
        assert res["removed"] == 3
        assert res["remapped"] >= 1
        # Idempotent second run does nothing
        assert backends_svc.reconcile_yaob_catalogue(s) == {"removed": 0, "remapped": 0}
        # Only canonical model remains on the backend
        rem = list(s.query(Model).filter(Model.backend_id == b.id).all())
        assert [m.id for m in rem] == [cid_canon]
        # Historical message remapped to canonical
        msgs = list(s.query(Message).filter(Message.conversation_id == conv.id).all())
        assert [m.model_id for m in msgs] == [cid_canon]
        # Legacy aliases and merged PKs still resolve silently to canonical
        assert services.resolve_model(s, "yaob-n119m-c4b").id == cid_canon
        assert services.resolve_model(s, cid_dup).id == cid_canon
        assert services.resolve_model(s, cid_rag).id == cid_canon

    # Catalog and /api/chat/models expose ONLY the single canonical Yaob entry, and NEVER auto_prepare
    cat = owner.get("/api/models/catalog?operation=text").json()
    yaob_cat = [m for m in cat["models"] + cat["unusable"] if "yaob" in m["alias"].lower()]
    assert [m["alias"] for m in yaob_cat] == ["Yaob N119M-C4B"]
    assert all("auto_prepare" not in m for m in yaob_cat)
    # Eager /prepare endpoint must not exist (true lazy loading: load only on actual inference)
    prep_resp = owner.post(f"/api/models/{cid_canon}/prepare")
    assert prep_resp.status_code in (404, 405)
    chat_m = [m for m in owner.get("/api/chat/models").json() if "yaob" in m["alias"].lower()]
    assert [m["alias"] for m in chat_m] == ["Yaob N119M-C4B"]


@pytest.mark.asyncio
async def test_readiness_is_strictly_readonly_and_does_not_load():
    ad = YaobAdapter("http://127.0.0.1:18843/v1", "key", {"systemd_unit": "yaob-mpn14b.service", "admission": False})
    ad._fetch_status = AsyncMock(return_value={"core": {"loaded": False}, "encoder": {"loaded": False}, "mpn": {"loaded": True, "origin": True}, "loading": False})  # type: ignore[method-assign]
    ad._start_backend = AsyncMock()  # type: ignore[method-assign]
    ad._trigger_load = AsyncMock()  # type: ignore[method-assign]
    r = await ad.readiness("yaob-n119m-c4b")
    assert r["ready"] is False
    assert r["state"] == "idle"
    ad._start_backend.assert_not_awaited()
    ad._trigger_load.assert_not_awaited()


@pytest.mark.asyncio
async def test_concurrent_ensure_ready_deduplicates_load():
    import asyncio

    ad = YaobAdapter("http://127.0.0.1:28843/v1", "key", {"admission": False})
    loaded = {"ready": False, "loading": False}

    async def fake_fetch(timeout=4.0):
        if loaded["ready"]:
            return {"core": {"loaded": True}, "encoder": {"loaded": True}, "mpn": {"loaded": True, "origin": True, "origin_health": {"ok": True}}, "loading": False}
        return {"core": {"loaded": False}, "encoder": {"loaded": False}, "mpn": {"loaded": True, "origin": True}, "loading": loaded["loading"]}

    async def fake_trigger():
        loaded["loading"] = True
        await asyncio.sleep(0.05)
        loaded["ready"] = True
        loaded["loading"] = False

    ad._fetch_status = fake_fetch  # type: ignore[method-assign]
    ad._trigger_load = AsyncMock(side_effect=fake_trigger)  # type: ignore[method-assign]
    ad._health_ok = AsyncMock(side_effect=lambda *a, **kw: loaded["ready"])  # type: ignore[method-assign]

    async def run_one():
        return [ev async for ev in ad.ensure_ready("yaob-n119m-c4b")]

    with patch("semechka.adapters.yaob_adapter.POLL_SECONDS", 0.01):
        ev1, ev2 = await asyncio.gather(run_one(), run_one())

    # Only ONE load triggered for two concurrent inference requests
    ad._trigger_load.assert_awaited_once()
    assert any(e.get("state") == "loading" for e in ev1)
    assert any(e.get("state") == "loading" for e in ev2)
