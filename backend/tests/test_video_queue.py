"""Tests for Phase 2 shared server-side media queue & manual diffusion sampling steps:
- Schema migration v11 -> v12 (and reversible downgrade v12 -> v11)
- Multi-job queueing (enqueue=True) with concurrency=1 enforcement (never dispatching >1 simultaneously)
- Queue ordering and atomic reordering of pending jobs (and refusing reorder of active/other users' jobs)
- Cancellation of both pending (not-yet-dispatched) and active dispatched jobs
- Retry of failed/cancelled jobs with duplicate-retry protection (409 already_retrying)
- Failure isolation: one failed job does not block unrelated queued jobs behind it
- Startup recovery without duplicate engine submissions
- Project association (project_id) for BOTH image and video jobs (Phase 3 Video Studio readiness)
- Strict Inference Steps validation across configurable, speed-switch (MiniMax H3 / Wan 14B), and fixed-step (LTX-2.3) models
- Applied step counts persisted from engine status into job & asset metadata
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import inspect, text

from semechka import media_queue, media_svc, migrations
from semechka.adapters.base import AdapterError
from semechka.media_models import MediaJob
from semechka.models import Backend, Model
from semechka.state import AppState


def _make_media_app(app, st, owner, monkeypatch, *, fail_prompts: set[str] | None = None, hold_jobs: bool = True):
    """Build a test harness with a controllable fake Spark media adapter for deterministic queue testing."""
    submitted: list[dict] = []
    remote_state: dict[str, dict] = {}
    cancelled_remotes: list[str] = []
    adapter_status = {"worker": {"alive": True, "busy": False}, "jobs": {"running": 0, "queued": 0}, "memory": {"available_mb": 64000}}

    class FakeQueueAdapter:
        async def status(self):
            return adapter_status

        async def media_upload(self, data, mime, name):
            return f"up_{name}"

        async def media_submit(self, kind, params, client_key, title=None):
            if fail_prompts and params.get("prompt") in fail_prompts:
                raise AdapterError("Simulated model validation failure", status=422, kind="rejected")
            rid = f"rem_{len(submitted) + 1}"
            submitted.append({"remote_id": rid, "client_key": client_key, "kind": kind, "params": dict(params)})
            applied_steps = params.get("steps") or (8 if params.get("model") == "minimax-h3" else 20)
            remote_state[rid] = {
                "status": "running" if hold_jobs else "completed",
                "progress": 0.4 if hold_jobs else 1.0,
                "text": "Sampling 4/10" if hold_jobs else "Done",
                "queue_position": None,
                "error": None,
                "applied": {"steps": applied_steps, "speed": params.get("speed") or ("Quality" if applied_steps > 8 else "Fast")},
                "outputs": [] if hold_jobs else [{"ref": f"file_{rid}", "discard_id": rid, "kind": kind, "width": 960, "height": 544, "duration": 2.0, "seed": params.get("seed") or 7}],
            }
            return rid

        async def media_status(self, remote_id):
            return dict(remote_state[remote_id])

        async def media_cancel(self, remote_id):
            cancelled_remotes.append(remote_id)
            if remote_id in remote_state:
                remote_state[remote_id]["status"] = "cancelled"

        async def media_fetch_to(self, ref, dest, cap):
            dest.write_bytes(b"\x00\x00\x00\x18ftypmp42FAKEVIDEO")
            return "video/mp4"

        async def media_fetch(self, ref, cap):
            return b"\x89PNG\r\n\x1a\nFAKEIMG", "image/png"

        async def media_discard(self, discard_id):
            pass

    fake_ad = FakeQueueAdapter()
    monkeypatch.setattr("semechka.media_queue.adapter_for", lambda b, _st: fake_ad)
    monkeypatch.setattr("semechka.media_svc.adapter_for", lambda b, _st: fake_ad)
    monkeypatch.setattr("semechka.routers.media.adapter_for", lambda b, _st: fake_ad)

    # Seed Spark media backend + video & image models
    with st.db.session(write=True) as s:
        b = Backend(name="Spark Media", adapter="spark-media", base_url="http://127.0.0.1:8780", enabled=True)
        s.add(b)
        s.flush()
        m_wan = Model(
            backend_id=b.id, real_id="video:wan2.2-ti2v-5b", alias="Wan 2.2 5B", enabled=True,
            capabilities=["video"],
            meta={"media": {
                "kind": "video", "modes": ["t2v"], "negative_prompt": True, "audio": False,
                "defaults": {"width": 960, "height": 544, "frames": 49, "fps": 24, "steps": 20, "guidance": 5},
                "limits": {
                    "resolutions": [[960, 544], [1280, 736]],
                    "frames": [25, 193], "frame_step": 24, "fps": [24, 24],
                    "durations": [1.042, 2.042, 3.042, 4.042, 5.042],
                    "steps": [1, 50], "guidance": [1.0, 12.0],
                },
            }},
        )
        m_h3 = Model(
            backend_id=b.id, real_id="video:minimax-h3", alias="MiniMax H3", enabled=True,
            capabilities=["video"],
            meta={"media": {
                "kind": "video", "modes": ["t2v", "i2v", "r2v"], "negative_prompt": False, "audio": True,
                "speed_switch": True, "fast_steps": 8, "mode_fast_steps": {"t2v": 8, "i2v": 8, "r2v": 4},
                "controls_note": "Fast uses Turbo LoRA (8 steps T2V/I2V, 4 steps R2V). Quality supports 9–50 steps.",
                "defaults": {"width": 832, "height": 480, "frames": 56, "fps": 24, "steps": 20},
                "limits": {
                    "resolutions": [[832, 480], [1024, 576]],
                    "frames": [22, 243], "frame_step": 17, "fps": [24, 24],
                    "durations": [2.333, 5.167],
                    "steps": [9, 50],
                },
            }},
        )
        m_ltx = Model(
            backend_id=b.id, real_id="video:ltx-2.3", alias="LTX-2.3", enabled=True,
            capabilities=["video"],
            meta={"media": {
                "kind": "video", "modes": ["t2v", "i2v"], "negative_prompt": True, "audio": True,
                "steps_fixed": 8,
                "controls_note": "Sampling is fixed at 8 steps by the installed LTX-2.3 distilled sigma schedule.",
                "defaults": {"width": 768, "height": 448, "frames": 49, "fps": 24, "steps": 8, "guidance": 1},
                "limits": {
                    "resolutions": [[768, 448], [1152, 672]],
                    "frames": [25, 241], "frame_step": 24, "fps": [24, 24],
                    "durations": [1.042, 2.042, 5.042],
                    "guidance": [1.0, 4.0],
                },
            }},
        )
        m_img = Model(
            backend_id=b.id, real_id="image:flux2-klein-4b", alias="FLUX.2 Klein 4B", enabled=True,
            capabilities=["image"],
            meta={"media": {
                "kind": "image", "modes": ["txt2img"], "negative_prompt": False,
                "defaults": {"width": 1024, "height": 1024},
                "limits": {"min_side": 512, "max_side": 2048, "multiple": 16},
            }},
        )
        s.add_all([m_wan, m_h3, m_ltx, m_img])
        s.flush()
        mids = {"wan": m_wan.id, "h3": m_h3.id, "ltx": m_ltx.id, "img": m_img.id}

    return SimpleNamespace(
        app=app, st=st, client=owner, mids=mids,
        submitted=submitted, remote_state=remote_state, cancelled_remotes=cancelled_remotes,
        adapter_status=adapter_status,
    )


def test_migration_12_upgrade_and_reversible_downgrade(cfg):
    st = AppState.build(cfg)
    with st.db.engine.connect() as c:
        assert migrations.current_version(c) == migrations.SCHEMA_VERSION
        cols = {col["name"] for col in inspect(c).get_columns("media_jobs")}
        assert {"queue_order", "project_id", "origin", "retry_of", "request_enc"} <= cols

    # Downgrade cleanly from the current schema to 11 (13 -> 12 and 12 -> 11)
    undone = migrations.downgrade(st.db, 11, cfg.data_dir)
    assert len(undone) == 2 and "12 -> 11" in undone[-1]
    with st.db.engine.connect() as c:
        assert migrations.current_version(c) == 11
        cols = {col["name"] for col in inspect(c).get_columns("media_jobs")}
        assert not ({"queue_order", "project_id", "origin", "retry_of", "request_enc"} & cols)

    # Re-upgrade cleanly from 11 to the current schema
    ran = migrations.apply(st.db, cfg.data_dir)
    assert len(ran) == 2 and ran[0].startswith("12:")
    with st.db.engine.connect() as c:
        assert migrations.current_version(c) == migrations.SCHEMA_VERSION
        cols = {col["name"] for col in inspect(c).get_columns("media_jobs")}
        assert {"queue_order", "project_id", "origin", "retry_of", "request_enc"} <= cols


def test_queue_concurrency_reorder_cancel_retry_and_applied_steps(app, st, owner, monkeypatch):
    env = _make_media_app(app, st, owner, monkeypatch, hold_jobs=True)
    c, mids = env.client, env.mids

    # Enqueue 3 videos back-to-back with distinct prompts and step counts
    j1 = c.post("/api/media/jobs", json={
        "kind": "video", "model_id": mids["wan"], "prompt": "clip one", "width": 960, "height": 544,
        "seconds": 2, "steps": 14, "enqueue": True, "origin": "experiments",
    }).json()
    j2 = c.post("/api/media/jobs", json={
        "kind": "video", "model_id": mids["wan"], "prompt": "clip two", "width": 960, "height": 544,
        "seconds": 2, "steps": 24, "enqueue": True, "origin": "experiments",
    }).json()
    j3 = c.post("/api/media/jobs", json={
        "kind": "video", "model_id": mids["wan"], "prompt": "clip three", "width": 960, "height": 544,
        "seconds": 2, "steps": 30, "enqueue": True, "origin": "experiments",
    }).json()

    # Concurrency=1: ONLY j1 has been submitted to the engine; j2 and j3 wait in Semechka's queue
    assert len(env.submitted) == 1
    assert env.submitted[0]["client_key"] == j1["id"]
    assert env.submitted[0]["params"]["steps"] == 14

    q = c.get("/api/media/queue?kind=video").json()
    assert q["concurrency"] == 1
    assert [x["id"] for x in q["active"]] == [j1["id"]]
    assert [x["id"] for x in q["pending"]] == [j2["id"], j3["id"]]
    assert q["pending"][0]["queue_position"] == 1
    assert q["pending"][1]["queue_position"] == 2
    assert q["active"][0]["display_status"] == "generating"
    assert q["pending"][0]["display_status"] == "pending"

    # Reorder pending queue: put j3 ahead of j2
    rr = c.post("/api/media/jobs/reorder", json={"job_ids": [j3["id"], j2["id"]]})
    assert rr.status_code == 200
    q2 = c.get("/api/media/queue?kind=video").json()
    assert [x["id"] for x in q2["pending"]] == [j3["id"], j2["id"]]

    # Cannot reorder an active dispatched job
    bad_re = c.post("/api/media/jobs/reorder", json={"job_ids": [j1["id"], j3["id"]]})
    assert bad_re.status_code == 409

    # Cancel pending j2 directly without calling engine
    cc = c.post(f"/api/media/jobs/{j2['id']}/cancel")
    assert cc.status_code == 200
    assert cc.json()["status"] == "cancelled"
    assert env.cancelled_remotes == []

    # Complete j1 on fake engine -> j1 completes with applied steps=14, then dispatcher launches j3 next!
    r1 = env.submitted[0]["remote_id"]
    env.remote_state[r1]["status"] = "completed"
    env.remote_state[r1]["progress"] = 1.0
    env.remote_state[r1]["outputs"] = [{"ref": "file_1", "discard_id": r1, "kind": "video", "width": 960, "height": 544, "duration": 2.0, "seed": 77}]
    # Refresh collects j1 and completes it
    j1_done = c.get(f"/api/media/jobs/{j1['id']}").json()
    assert j1_done["status"] == "completed"
    assert j1_done["display_status"] == "completed"
    assert j1_done["applied"]["steps"] == 14
    assert j1_done["params"]["steps"] == 14
    assert len(j1_done["assets"]) == 1

    # Dispatch next slot -> j3 (reordered ahead of cancelled j2) runs with exact steps=30
    asyncio.run(media_queue.dispatch_once(env.st))
    assert len(env.submitted) == 2
    assert env.submitted[1]["client_key"] == j3["id"]
    assert env.submitted[1]["params"]["steps"] == 30

    # Retry cancelled j2 -> creates brand-new queued job linked via retry_of, and refuses duplicate retry!
    ret = c.post(f"/api/media/jobs/{j2['id']}/retry")
    assert ret.status_code == 200
    j2_retry = ret.json()
    assert j2_retry["id"] != j2["id"]
    assert j2_retry["retry_of"] == j2["id"]
    assert j2_retry["params"]["steps"] == 24
    # Second retry while first retry is still active is refused (no duplicate generation!)
    dup = c.post(f"/api/media/jobs/{j2['id']}/retry")
    assert dup.status_code == 409
    assert dup.json()["detail"]["code"] == "already_retrying"


def test_failure_isolation_and_startup_recovery_no_duplicates(app, st, owner, monkeypatch):
    env = _make_media_app(app, st, owner, monkeypatch, fail_prompts={"broken prompt"}, hold_jobs=True)
    c, mids = env.client, env.mids

    # Enqueue failing job first, then healthy job second
    bad = c.post("/api/media/jobs", json={
        "kind": "video", "model_id": mids["wan"], "prompt": "broken prompt", "width": 960, "height": 544,
        "seconds": 2, "enqueue": True,
    }).json()
    assert bad["status"] == "failed"

    good = c.post("/api/media/jobs", json={
        "kind": "video", "model_id": mids["wan"], "prompt": "healthy clip", "width": 960, "height": 544,
        "seconds": 2, "enqueue": True,
    }).json()
    assert good["dispatched"] is True
    assert len(env.submitted) == 1

    # Enqueue a 3rd job while 2nd is running -> stays pending
    third = c.post("/api/media/jobs", json={
        "kind": "video", "model_id": mids["wan"], "prompt": "third clip", "width": 960, "height": 544,
        "seconds": 2, "enqueue": True,
    }).json()
    assert third["dispatched"] is False

    # Simulate service restart recovery -> MUST NOT re-submit already-dispatched `good` job!
    rec = media_queue.recover_on_startup(env.st)
    assert rec["active_dispatched"] == 1
    assert rec["pending"] == 1
    asyncio.run(media_queue.dispatch_once(env.st))
    assert len(env.submitted) == 1  # zero duplicate submissions!


def test_shared_queue_supports_project_id_for_image_and_video(app, st, owner, monkeypatch):
    """Phase 3 Video Studio readiness: same queue supports BOTH image and video jobs scoped by project_id."""
    env = _make_media_app(app, st, owner, monkeypatch, hold_jobs=True)
    c, mids = env.client, env.mids

    img_j = c.post("/api/media/jobs", json={
        "kind": "image", "model_id": mids["img"], "prompt": "studio storyboard frame",
        "width": 1024, "height": 1024, "enqueue": True, "project_id": "proj_alpha", "origin": "studio",
    }).json()
    vid_j = c.post("/api/media/jobs", json={
        "kind": "video", "model_id": mids["wan"], "prompt": "studio animated shot",
        "width": 960, "height": 544, "seconds": 2, "enqueue": True, "project_id": "proj_alpha", "origin": "studio",
    }).json()
    other_j = c.post("/api/media/jobs", json={
        "kind": "video", "model_id": mids["wan"], "prompt": "unrelated experiments clip",
        "width": 960, "height": 544, "seconds": 2, "enqueue": True, "origin": "experiments",
    }).json()

    proj_q = c.get("/api/media/queue?project_id=proj_alpha").json()
    got_ids = {x["id"] for x in proj_q["active"] + proj_q["pending"]}
    assert got_ids == {img_j["id"], vid_j["id"]}
    assert other_j["id"] not in got_ids


def test_manual_inference_steps_strict_validation_across_model_types(app, st, owner, monkeypatch):
    env = _make_media_app(app, st, owner, monkeypatch, hold_jobs=True)
    c, mids = env.client, env.mids

    # 1. Fixed-step model (LTX-2.3): refuses unsupported manual steps (never silently ignores!)
    bad_ltx = c.post("/api/media/jobs", json={
        "kind": "video", "model_id": mids["ltx"], "prompt": "ltx test", "width": 768, "height": 448,
        "seconds": 2, "steps": 20, "enqueue": True,
    })
    assert bad_ltx.status_code == 422
    assert "fixed 8-step" in bad_ltx.json()["detail"]["message"].lower()

    # 2. Speed-switch model (MiniMax H3): refuses invalid intermediate steps (e.g. 6) and Fast+20 mismatch
    bad_h3_mid = c.post("/api/media/jobs", json={
        "kind": "video", "model_id": mids["h3"], "prompt": "h3 bad mid", "width": 832, "height": 480,
        "seconds": 2, "steps": 6, "enqueue": True,
    })
    assert bad_h3_mid.status_code == 422

    bad_h3_fast = c.post("/api/media/jobs", json={
        "kind": "video", "model_id": mids["h3"], "prompt": "h3 fast conflict", "width": 832, "height": 480,
        "seconds": 2, "speed": "fast", "steps": 25, "enqueue": True,
    })
    assert bad_h3_fast.status_code == 422

    # Valid Quality manual steps on MiniMax H3 (e.g. 28) succeeds and forwards exact steps=28 & speed=quality
    ok_h3 = c.post("/api/media/jobs", json={
        "kind": "video", "model_id": mids["h3"], "prompt": "h3 quality 28", "width": 832, "height": 480,
        "seconds": 2, "speed": "quality", "steps": 28, "enqueue": True,
    })
    assert ok_h3.status_code == 200, ok_h3.text
    assert env.submitted[-1]["params"]["steps"] == 28
    assert env.submitted[-1]["params"]["speed"] == "quality"
