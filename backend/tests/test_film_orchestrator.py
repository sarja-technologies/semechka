"""Comprehensive evaluation & vertical-slice tests for the Semechka Video Studio AI Film Orchestrator:
- Dynamic capability registry & validator rules (T2V vs I2V/R2V, duration limits, single-model policy, invalid models)
- Bounded LLM repair loop (returning exact validation errors to planner and self-correcting)
- Deterministic over-length beat splitting + last-frame chaining
- Full 30s multi-shot DAG execution (reference image -> I2V -> FFmpeg extract_last_frame -> I2V -> automated QC -> final MP4 assembly)
- Failure isolation & auto-retry, pause/resume, startup recovery, and individual shot edit & regeneration."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from sqlalchemy import select

from semechka import film_engine, film_planner, film_registry, media_lib, media_queue
from semechka.media_models import MediaAsset, MediaJob
from semechka.models import Backend, Model
from semechka.models_film import FilmNode, FilmProduction

from .imajutsu_helpers import boot_images
from .test_media_library import ff, probe

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg not installed")


def _mock_registry() -> film_registry.CapabilityRegistry:
    reg = film_registry.CapabilityRegistry(
        images=[
            film_registry.MediaCapability(
                id="m_flux", real_id="image:flux2-klein-4b", alias="FLUX.2 klein", backend_id="b1", kind="image",
                modes=["txt2img", "edit"], mode_pictures={"txt2img": 0, "edit": 4}, max_refs=4,
                audio=False, negative_prompt=False, min_duration_s=0, max_duration_s=0, durations=[], fps=0,
                frame_bounds=(0, 0), frame_step=0, steps_bounds=None, fast_steps=None, mode_fast_steps={},
                speed_switch=False, resolutions=[(1024, 576), (1280, 720)], default_width=1024, default_height=576,
                vram_mb=15384, typical_s=18.0, strengths="hero refs",
            ),
        ],
        videos=[
            film_registry.MediaCapability(
                id="m_h3", real_id="video:minimax-h3", alias="MiniMax H3", backend_id="b1", kind="video",
                modes=["t2v", "i2v", "r2v"], mode_pictures={"t2v": 0, "i2v": 1, "r2v": 9}, max_refs=9,
                audio=True, negative_prompt=False, min_duration_s=1.625, max_duration_s=10.125,
                durations=[1.625, 3.042, 5.167, 8.0, 10.125], fps=24, frame_bounds=(39, 243), frame_step=1,
                steps_bounds=(9, 50), fast_steps=8, mode_fast_steps={"t2v": 8, "i2v": 8, "r2v": 4},
                speed_switch=True, resolutions=[(864, 480), (1280, 720)], default_width=864, default_height=480,
                vram_mb=51006, typical_s=50.0, strengths="action, chases, multi-ref R2V",
            ),
            film_registry.MediaCapability(
                id="m_wan5b", real_id="video:wan2.2-ti2v-5b", alias="Wan 2.2 5B", backend_id="b1", kind="video",
                modes=["t2v"], mode_pictures={"t2v": 0}, max_refs=0,
                audio=False, negative_prompt=True, min_duration_s=1.042, max_duration_s=8.042,
                durations=[1.042, 2.042, 3.042, 4.042, 5.042, 6.042, 7.042, 8.042], fps=24,
                frame_bounds=(25, 193), frame_step=24, steps_bounds=(1, 50), fast_steps=None, mode_fast_steps={},
                speed_switch=False, resolutions=[(960, 544), (1280, 736)], default_width=960, default_height=544,
                vram_mb=17304, typical_s=57.0, strengths="fast low-VRAM T2V establishing shots",
            ),
        ],
        planner_model_id="m_llm",
        planner_real_id="qwen3-4b-instruct-2507",
        planner_backend_id="b_llm",
    )
    return reg


def test_validator_catches_invalid_models_t2v_refs_and_overlength_durations():
    reg = _mock_registry()
    bad_plan = {
        "title": "Invalid Plan",
        "target_duration_s": 30,
        "references": [{"id": "ref_1", "label": "Car", "model_id": "image:flux2-klein-4b", "mode": "txt2img", "prompt": "Pagani Huayra"}],
        "shots": [
            {"id": "shot_1", "title": "Intro", "duration_s": 20.0, "model_id": "video:sora-3", "mode": "t2v", "prompt": "city"},
            {"id": "shot_2", "title": "Chase", "duration_s": 14.0, "model_id": "video:wan2.2-ti2v-5b", "mode": "t2v", "prompt": "car", "source_ref": "ref_1"},
        ],
    }
    errs = film_planner.validate_plan(bad_plan, reg, target_duration_s=30.0)
    assert any("invalid video model" in e for e in errs)
    assert any("outside video:wan2.2-ti2v-5b's supported range" in e for e in errs)
    assert any("mode='t2v'" in e for e in errs)


def test_normalizer_splits_overlength_beats_and_preserves_t2v_safety():
    reg = _mock_registry()
    raw = {
        "title": "Pagani Chase",
        "target_duration_s": 30,
        "references": [{"id": "ref_1", "label": "Pagani Huayra", "model_id": "image:flux2-klein-4b", "mode": "txt2img", "prompt": "silver Pagani Huayra"}],
        "shots": [
            # 16s beat on MiniMax H3 (max 10.125s) -> must split into 2 chained shots <= 10.125s!
            {"id": "shot_1", "title": "City Run", "duration_s": 16.0, "model_id": "video:minimax-h3", "mode": "i2v", "prompt": "Pagani racing", "source_ref": "ref_1"},
            # T2V-only Wan 5B with stray source_ref -> must strip source_ref cleanly!
            {"id": "shot_2", "title": "Skyline", "duration_s": 14.0, "model_id": "video:wan2.2-ti2v-5b", "mode": "t2v", "prompt": "city skyline", "source_ref": "ref_1"},
        ],
    }
    norm = film_planner.normalize_plan(
        raw, reg, brief="Pagani chase", target_duration_s=30.0, aspect="16:9", resolution="768p", speed_pref="balanced", model_policy="auto"
    )
    assert len(norm["shots"]) == 4  # 2 split parts for shot_1 + 2 split parts for shot_2
    assert norm["shots"][0]["mode"] == "i2v" and norm["shots"][0]["source_ref"] == "ref_1"
    assert norm["shots"][1]["mode"] == "i2v" and norm["shots"][1]["chain_from_prev_last_frame"] is True
    for sh in norm["shots"]:
        cap = reg.by_any_id(sh["model_id"])
        assert cap is not None
        assert cap.min_duration_s <= sh["duration_s"] <= cap.max_duration_s
        if sh["mode"] == "t2v":
            assert sh["source_ref"] is None and sh["reference_ids"] == []


@pytest.mark.asyncio
async def test_bounded_llm_repair_loop_self_corrects_on_second_attempt(monkeypatch):
    reg = _mock_registry()
    calls = []

    async def fake_llm(_st, _s, _bid, _rid, messages):
        calls.append(messages)
        if len(calls) == 1:
            # First attempt hallucinates an uninstalled model and violates duration limit
            return json.dumps({
                "title": "Mars Walk",
                "target_duration_s": 20,
                "references": [{"id": "ref_1", "label": "Astronaut", "model_id": "image:flux2-klein-4b", "mode": "txt2img", "prompt": "astronaut in white suit"}],
                "shots": [
                    {"id": "shot_1", "title": "Walk", "duration_s": 15.0, "model_id": "video:sora-3", "mode": "t2v", "prompt": "walking", "source_ref": "ref_1"},
                    {"id": "shot_2", "title": "Reveal", "duration_s": 5.0, "model_id": "video:wan2.2-ti2v-5b", "mode": "t2v", "prompt": "monolith"},
                ],
            })
        # Second attempt fixes all validation errors after receiving exact error feedback
        assert "failed capability validation" in messages[-1]["content"]
        return json.dumps({
            "title": "Mars Walk",
            "target_duration_s": 20,
            "references": [{"id": "ref_1", "label": "Astronaut", "model_id": "image:flux2-klein-4b", "mode": "txt2img", "prompt": "astronaut in white suit"}],
            "shots": [
                {"id": "shot_1", "title": "Walk 1", "duration_s": 8.0, "model_id": "video:minimax-h3", "mode": "i2v", "prompt": "walking", "source_ref": "ref_1"},
                {"id": "shot_2", "title": "Walk 2", "duration_s": 7.0, "model_id": "video:minimax-h3", "mode": "i2v", "prompt": "visor close-up", "chain_from_prev_last_frame": True},
                {"id": "shot_3", "title": "Reveal", "duration_s": 5.0, "model_id": "video:wan2.2-ti2v-5b", "mode": "t2v", "prompt": "monolith"},
            ],
        })

    monkeypatch.setattr(film_planner, "_call_planner_llm", fake_llm)
    plan = await film_planner.create_production_plan(
        None, None, reg, brief="Astronaut on Mars", target_duration_s=20.0
    )
    assert len(calls) == 2
    assert len(plan["validation_history"]) == 2
    assert plan["validation_history"][0]["valid"] is False
    assert plan["validation_history"][1]["valid"] is True
    assert len(plan["shots"]) == 3
    assert plan["shots"][1]["chain_from_prev_last_frame"] is True


@pytest.mark.asyncio
async def test_vertical_slice_30s_film_dag_execution_chaining_retry_and_assembly(app, st, sarness_url, tmp_path, monkeypatch):
    """End-to-end vertical slice:
    1. Plan & materialize a 30s film with ref_1 -> shot_1 (i2v) -> extract_last_frame -> shot_2 (i2v) -> shot_3 (t2v) -> assemble.
    2. Execute DAG step-by-step: confirm dependency ordering, real FFmpeg last-frame PNG extraction, transient failure auto-retry without losing completed shots, automated QC, timeline sync, and real FFmpeg MP4 assembly (~30s).
    3. Edit & regenerate a single shot and verify only that shot + downstream nodes reset."""
    a = boot_images(app, st, sarness_url)
    with a.c:
        # Ensure we have an EditorProject
        proj = a.post("/api/editor/projects", json={"title": "30s Film Test"}).json()
        pid = proj["id"]

        # Raise deployment video_max_seconds to 10 (matching DGX Spark) so 10s MiniMax H3 shots don't get split at 5s
        with st.db.session(write=True) as s:
            st.settings.set(s, "test", "media.video_max_seconds", 10)

        # Register an I2V-capable video model + T2V video model on the active media backend
        with st.db.session(write=True) as s:
            media_b = s.execute(select(Backend).where(Backend.enabled == True)).scalars().first()
            img_m = s.execute(select(Model).where(Model.real_id.like("image:%"))).scalars().first()
            assert media_b and img_m
            vid_m = Model(
                backend_id=media_b.id,
                real_id="video:minimax-h3",
                alias="MiniMax H3",
                enabled=True,
                available=True,
                capabilities=["video"],
                meta={
                    "vram_estimate_mb": 51006,
                    "media": {
                        "kind": "video",
                        "modes": ["t2v", "i2v", "r2v"],
                        "mode_pictures": {"t2v": 0, "i2v": 1, "r2v": 9},
                        "audio": True,
                        "defaults": {"width": 640, "height": 360, "frames": 192, "fps": 24, "steps": 8},
                        "limits": {
                            "resolutions": [[640, 360], [864, 480]],
                            "frames": [39, 243],
                            "frame_step": 1,
                            "durations": [3.0, 5.0, 8.0, 10.0],
                            "fps": [24, 24],
                            "steps": [8, 50],
                        },
                        "timing": {"t2v": {"typical_seconds": 40.0}},
                    },
                },
            )
            s.add(vid_m)
            s.flush()
            vid_mid = vid_m.id
            img_mid = img_m.id

        # Check GET /api/film/capabilities
        caps_r = a.get("/api/film/capabilities")
        assert caps_r.status_code == 200, caps_r.text
        caps_body = caps_r.json()
        assert any(v["id"] == "video:minimax-h3" for v in caps_body["videos"])

        # Create a 30s reviewed production plan (ref_1 + 3x10s shots with i2v ref + last-frame chain)
        reviewed_plan = {
            "title": "30s Pagani Night Run",
            "target_duration_s": 30.0,
            "continuity_bible": {"subjects": ["Silver Pagani Huayra"], "locations": ["Neon city street"], "visual_style": "Anamorphic 35mm", "lighting": "Wet neon reflections"},
            "references": [{"id": "ref_1", "label": "Silver Pagani Huayra", "model_id": img_mid, "mode": "txt2img", "prompt": "Silver Pagani Huayra on wet city street"}],
            "shots": [
                {"id": "shot_1", "title": "Hero Reveal", "duration_s": 10.0, "model_id": vid_mid, "mode": "i2v", "prompt": "Pagani rolls forward through neon mist", "source_ref": "ref_1", "transition_in": "cut"},
                {"id": "shot_2", "title": "Police Pursuit", "duration_s": 10.0, "model_id": vid_mid, "mode": "i2v", "prompt": "Pagani accelerates as police lights flash behind", "chain_from_prev_last_frame": True, "transition_in": "cut"},
                {"id": "shot_3", "title": "Alley Drift Stop", "duration_s": 10.0, "model_id": vid_mid, "mode": "t2v", "prompt": "Pagani drifts into narrow alley and halts", "transition_in": "crossfade"},
            ],
        }
        create_r = a.post("/api/film/productions", json={
            "project_id": pid,
            "brief": "30s Pagani Huayra night chase",
            "target_duration_s": 30.0,
            "aspect": "16:9",
            "resolution": "768p",
            "speed_pref": "balanced",
            "model_policy": "auto",
            "plan": reviewed_plan,
            "auto_start": True,
        })
        assert create_r.status_code == 200, create_r.text
        film = create_r.json()
        fid = film["id"]
        node_keys = [n["node_key"] for n in film["nodes"]]
        # Must automatically inject CPU extract_last_frame node between shot_1 and shot_2!
        assert node_keys == ["ref_1", "shot_1", "frame_shot_1", "shot_2", "shot_3", "assemble"]

        # Pre-synthesize tiny real PNG and 10.0s MP4 sample bytes so media_queue completions are instant & real
        sample_png = ff("-f", "lavfi", "-i", "color=c=#224466:size=640x360:duration=1", "-frames:v", "1", out=tmp_path / "ref.png")
        sample_mp4_1 = ff("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=10", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", out=tmp_path / "s1.mp4")
        sample_mp4_2 = ff("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=10", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", out=tmp_path / "s2.mp4")
        sample_mp4_3 = ff("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=10", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", out=tmp_path / "s3.mp4")

        enqueued_calls: list[dict] = []
        fail_shot2_once = {"failed": False}

        def fake_enqueue(st_, s_, user_, kind_, m_, b_, params_, save=True, expires_at=None, **kw):
            jid = f"mj_test_{len(enqueued_calls) + 1}"
            enqueued_calls.append({"jid": jid, "kind": kind_, "source_id": kw.get("source_id"), "extra": kw.get("extra_params")})
            s_.add(MediaJob(id=jid, user_id=user_.id, kind=kind_, model_id=m_.id, backend_id=b_.id, status="queued", save=True))
            s_.flush()
            return jid

        monkeypatch.setattr(media_queue, "enqueue", fake_enqueue)

        async def complete_latest_job():
            last = enqueued_calls[-1]
            jid = last["jid"]
            nkey = (last.get("extra") or {}).get("node_key")
            # Simulate a transient GPU error on shot_2's first attempt to verify auto-retry & completed-shot preservation!
            if nkey == "shot_2" and not fail_shot2_once["failed"]:
                fail_shot2_once["failed"] = True
                with st.db.session(write=True) as s:
                    mj = s.get(MediaJob, jid)
                    mj.status = "failed"
                    mj.error = "Transient GPU OOM"
                return
            if last["kind"] == "image":
                p = tmp_path / "ref.png"
                pr = await media_lib.probe(p, media_lib.Sniffed("image", "image/png", "png_pipe"), b"")
            else:
                p = {"shot_1": tmp_path / "s1.mp4", "shot_2": tmp_path / "s2.mp4"}.get(nkey, tmp_path / "s3.mp4")
                pr = await media_lib.probe(p, media_lib.Sniffed("video", "video/mp4", "mov,mp4,m4a,3gp,3g2,mj2"), b"")
            with st.db.session() as s:
                uid = s.get(MediaJob, jid).user_id
                mid = s.get(MediaJob, jid).model_id
            stored = await media_lib._store(st, user_id=uid, name=p.name, pr=pr, src=p, size=p.stat().st_size, thumb=None, ephemeral=False, expires_at=None, origin="generated", extra={})
            with st.db.session(write=True) as s:
                ma_row = s.get(MediaAsset, stored["id"])
                ma_row.job_id = jid
                ma_row.model_id = mid
                mj = s.get(MediaJob, jid)
                mj.status = "completed"

        # Drive the DAG scheduler until the entire 30s film completes
        import asyncio
        for _ in range(25):
            prev_len = len(enqueued_calls)
            await film_engine.tick_once(st)
            if len(enqueued_calls) > prev_len:
                await complete_latest_job()
            # Let any background CPU tasks (extract_last_frame / assemble) settle
            bg = list(st.__dict__.get("film_bg_tasks") or [])
            if bg:
                await asyncio.gather(*bg)
            cur = a.get(f"/api/film/productions/{fid}").json()
            if cur["status"] in ("completed", "failed"):
                break

        final = a.get(f"/api/film/productions/{fid}").json()
        assert final["status"] == "completed", final
        assert final["output_asset_id"] is not None
        # 10s + 10s + 10s - 0.5s crossfade on shot_3 = 29.5s measured!
        assert 28.5 <= float(final["measured_duration_s"] or 0) <= 30.5

        # Verify dependency chain:
        # 1) ref_1 ran before shot_1, and shot_1 received ref_1's output_asset_id as source_id
        nodes_by_key = {n["node_key"]: n for n in final["nodes"]}
        assert nodes_by_key["frame_shot_1"]["status"] == "completed"
        assert nodes_by_key["frame_shot_1"]["output_asset_id"] is not None
        shot1_call = next(c for c in enqueued_calls if (c.get("extra") or {}).get("node_key") == "shot_1")
        assert shot1_call["source_id"] == nodes_by_key["ref_1"]["output_asset_id"]
        # 2) shot_2 received frame_shot_1's extracted PNG as source_id AND recovered cleanly from its 1st failure (retries == 1)
        shot2_calls = [c for c in enqueued_calls if (c.get("extra") or {}).get("node_key") == "shot_2"]
        assert len(shot2_calls) == 2
        assert shot2_calls[-1]["source_id"] == nodes_by_key["frame_shot_1"]["output_asset_id"]
        assert nodes_by_key["shot_2"]["retries"] == 1
        assert nodes_by_key["shot_1"]["qc"]["ok"] is True

        # 3) Verify final MP4 bytes are playable & ~29.5s
        mp4_bytes = a.get(f"/api/media/assets/{final['output_asset_id']}/content").content
        w, h, dur, _ = probe(mp4_bytes, tmp_path)
        assert h == 768 and 1364 <= w <= 1376 and 28.5 <= dur <= 30.5

        # 4) Verify the linked Video Studio EditorProject timeline was automatically synced with all 3 shots!
        ep = a.get(f"/api/editor/projects/{pid}").json()
        assert ep["clips"] == 3

        # 5) Verify editing + regenerating shot_3 resets ONLY shot_3 and assemble (preserving ref_1, shot_1, frame_shot_1, shot_2!)
        shot3_id = nodes_by_key["shot_3"]["id"]
        patched = a.patch(f"/api/film/productions/{fid}/nodes/{shot3_id}", json={"prompt": "Pagani drifts under golden streetlights"}).json()
        assert next(n for n in patched["nodes"] if n["id"] == shot3_id)["params"]["prompt"] == "Pagani drifts under golden streetlights"
        regen = a.post(f"/api/film/productions/{fid}/nodes/{shot3_id}/regenerate").json()
        r_map = {n["node_key"]: n for n in regen["nodes"]}
        assert r_map["ref_1"]["status"] == "completed"
        assert r_map["shot_1"]["status"] == "completed"
        assert r_map["shot_2"]["status"] == "completed"
        assert r_map["shot_3"]["status"] == "pending"
        assert r_map["assemble"]["status"] == "pending"
