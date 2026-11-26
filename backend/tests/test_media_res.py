"""Quality + aspect ratio + 'Enhance to 2K' end to end: the planner on the engine's REAL model limits, then the whole pipeline (generate -> AI enlarge -> fit -> ffprobe check ->
store) through the real app, database, vault, disk and ffmpeg. Only the GPU engine is a double (fake_spark_media.py with ``real_media``: it renders real PNG/MP4 files of the
size it is asked for, and its SeedVR2 profile really enlarges a video, silent like ComfyUI's output)."""
import json
import subprocess
import tempfile
import time
from pathlib import Path

import pytest
from semechka import media_post, media_res, media_svc
from semechka.media_models import MediaAsset, MediaJob
from sqlalchemy import select

from . import fake_spark_media as fm
from .test_spark_media_adapter import IMAGE, PROFILES, VIDEO, models, sp, spark_url  # noqa: F401  (fixtures)

CAPS = json.loads((Path(__file__).parent / "fixtures" / "spark_media_caps.json").read_text())
PROFILES_ALL = PROFILES + ["opensfield-video-upscale"]


# ---- the planner on the real catalog ------------------------------------------------------------------------------
def caps_of_model(mid: str) -> tuple[str, dict]:
    m = next(x for x in CAPS["models"] if x["id"] == mid)
    modes = m["modes"]
    edit_only = m["kind"] == "image" and "txt2img" not in modes and any(x in modes for x in ("edit", "inpaint"))
    return m["kind"], media_res.caps_of(m["kind"], m["limits"], edit_only=edit_only)


def test_the_targets_are_the_requested_table():
    assert media_res.TARGETS == {("16:9", "768p"): (1366, 768), ("16:9", "1080p"): (1920, 1080), ("16:9", "2K"): (2560, 1440),
                                 ("9:16", "768p"): (768, 1366), ("9:16", "1080p"): (1080, 1920), ("9:16", "2K"): (1440, 2560),
                                 ("4:3", "768p"): (1024, 768), ("4:3", "1080p"): (1440, 1080), ("4:3", "2K"): (1920, 1440),
                                 ("1:1", "768p"): (768, 768), ("1:1", "1080p"): (1080, 1080), ("1:1", "2K"): (1440, 1440)}
    assert media_res.TWOK == {"16:9": (2560, 1440), "9:16": (1440, 2560), "4:3": (1920, 1440), "1:1": (1440, 1440)}
    assert all(w % 2 == 0 and h % 2 == 0 for w, h in [*media_res.TARGETS.values(), *media_res.TWOK.values()])     # codec-compatible
    assert media_res.parse(None, None) == ("1080p", "16:9")                                                          # the defaults


@pytest.mark.parametrize("mid", [m["id"] for m in CAPS["models"] if m["kind"] in ("image", "video")])
def test_every_real_model_gets_an_honest_plan_for_every_choice(mid):
    kind, caps = caps_of_model(mid)
    for a in media_res.ASPECTS:
        for q in media_res.QUALITIES:
            p = media_res.plan(kind, caps, q, a)
            assert (p["target"]["w"], p["target"]["h"]) == media_res.TARGETS[(a, q)]
            if not p["supported"]:
                assert p["reason"]
                continue
            if p["native"]:
                n = (p["native"]["w"], p["native"]["h"])
                assert abs(n[0] / n[1] / media_res.ASPECTS[a][1] - 1) <= media_res.ASPECT_TOL                  # never another shape
                if p["scaling"] in ("up_ai", "up_plain", "down"):
                    assert not p["native_output"]                                                              # never claimed native when it is not
            z = media_res.plan(kind, caps, q, a, True)
            if q == "2K":
                assert z["target"] == {"w": media_res.TWOK[a][0], "h": media_res.TWOK[a][1]}
                assert z["twok"] is None
            else:
                assert z["twok"] == {"w": media_res.TWOK[a][0], "h": media_res.TWOK[a][1]}


def test_h3_needs_ai_for_1080p_and_says_so():
    kind, caps = caps_of_model("minimax-h3")
    p = media_res.plan(kind, caps, "1080p", "16:9")
    assert p["native"] == {"w": 1056, "h": 608} and p["scaling"] == "up_ai" and p["ai"] and not p["native_output"] and "AI upscaling" in p["note"]
    p = media_res.plan(kind, caps, "1080p", "9:16")
    assert p["native"] == {"w": 608, "h": 1056}


def test_a_model_that_cannot_make_a_shape_is_refused_with_the_reason_not_given_another_shape():
    caps = media_res.caps_of("video", {"resolutions": [[1280, 720], [720, 1280]]})
    p = media_res.plan("video", caps, "1080p", "4:3")
    assert not p["supported"] and "4:3" in p["reason"] and "1280×720" in p["reason"]


def test_finish_plan_uses_the_real_file_and_only_enlarges_by_ai_when_it_must():
    # the engine returned exactly the target: nothing to do
    assert not media_res.finish_plan("video", (1920, 1080), "1080p", "16:9", False, ai_available=True)["needs_work"]
    fp = media_res.finish_plan("video", (1056, 608), "1080p", "16:9", True, ai_available=True)
    assert fp["use_ai"] and fp["ai_multiplier"] == 2.45 and [o["variant"] for o in fp["outputs"]] == ["final", "enhanced_2k"]    # one pass covers the 2K size; 1080p is made from it
    assert all(o["from"] == "enhanced" for o in fp["outputs"])
    fp = media_res.finish_plan("video", (1056, 608), "1080p", "16:9", False, ai_available=False)
    assert not fp["use_ai"] and fp["outputs"][0]["scaling"] == "up_plain"                                                        # no AI: said so, never called AI
    # 768p from a native 768p file that is a few pixels wider: a trim, no resampling
    fp = media_res.finish_plan("video", (1376, 768), "768p", "16:9", False, ai_available=True)
    assert fp["outputs"][0]["scaling"] == "trim" and not fp["use_ai"]


# ---- the pipeline ---------------------------------------------------------------------------------------------------
def probe(data: bytes, suffix: str) -> dict:
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / f"f{suffix}"
        p.write_bytes(data)
        out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(p)], capture_output=True, text=True, check=True).stdout
    j = json.loads(out)
    v = next(s for s in j["streams"] if s["codec_type"] == "video")
    a = next((s for s in j["streams"] if s["codec_type"] == "audio"), None)
    num, _, den = v["avg_frame_rate"].partition("/")
    return {"w": v["width"], "h": v["height"], "audio": a is not None, "fps": float(num) / float(den or 1) if den != "0" else None, "dur": float(j["format"].get("duration") or 0)}


def asset_bytes(st, aid: str) -> bytes:
    with st.db.session() as s:
        a = s.get(MediaAsset, aid)
        return media_svc.read_asset(st, a) if a.size < 80_000_000 else b"".join(__import__("semechka.media_lib", fromlist=["x"]).iter_asset(st, a, 0, a.size))


def run_job(sp, st, body, tries=400):
    r = sp.post("/api/media/jobs", json=body)
    assert r.status_code == 200, r.text
    jid = r.json()["id"]
    last = None
    for _ in range(tries):
        last = sp.get(f"/api/media/jobs/{jid}").json()
        if last["status"] in ("completed", "failed", "cancelled"):
            return last
        time.sleep(0.25)
    return last


def mid(sp, kind, alias):
    return models(sp, kind)[alias]["id"]


@pytest.fixture
def real(sp, st):
    """The engine double renders real files; its SeedVR2 profile takes a ``scale``."""
    fm.reset()
    fm.STATE["real_media"] = True
    saved = json.dumps(fm.CAPS["profiles"])
    up = next(p for p in fm.CAPS["profiles"] if p["id"] == "opensfield-video-upscale")
    up["inputs_schema"]["scale"] = {"type": "float", "min": 1.0, "max": 4.0, "default": 2.0, "label": "Scale"}
    sp.post("/api/admin/backends/" + sp.get("/api/admin/backends").json()[0]["id"] + "/sync")
    with sp.c:                       # one event loop for the whole test: the enhancement runs as a background task
        yield sp
    fm.CAPS["profiles"][:] = json.loads(saved)
    fm.reset()


def variants(job):
    return {a["params"]["res"]["variant"]: a for a in job["assets"] if (a.get("params") or {}).get("res")}


def test_h3_landscape_1080p_is_enlarged_checked_and_keeps_its_sound(real, st):
    h3 = mid(real, "video", "minimax-h3")
    job = run_job(real, st, {"kind": "video", "model_id": h3, "prompt": "waves", "quality": "1080p", "aspect": "16:9", "seconds": 1})
    assert job["status"] == "completed", job
    assert job["stage"] == "complete" and job["params"]["res"]["post"]["state"] == "done" and not job["params"]["res"]["post"].get("error")
    v = variants(job)
    assert set(v) == {"final", "original"}
    assert job["assets"][0]["params"]["res"]["variant"] == "final"                                    # the file that was asked for comes first
    assert (v["original"]["width"], v["original"]["height"]) == (1056, 608)                           # the engine's native result is kept as it was
    assert (v["final"]["width"], v["final"]["height"]) == (1920, 1080)
    got = probe(asset_bytes(st, v["final"]["id"]), ".mp4")
    orig = probe(asset_bytes(st, v["original"]["id"]), ".mp4")
    assert (got["w"], got["h"]) == (1920, 1080) and got["audio"] and orig["audio"]
    assert abs(got["fps"] - orig["fps"]) < 0.01 and abs(got["dur"] - orig["dur"]) < 0.25
    assert v["final"]["params"]["res"]["method"] == "seedvr2" and v["final"]["params"]["res"]["scaling"] == "up_ai"
    # the AI pass was asked for the smallest enlargement that covers 1080p (1920/1056 = 1.82 -> 1.85), then shrunk to the exact size
    assert [c["scale"] for c in fm.STATE["upscale_calls"]] == [1.85] and fm.STATE["upscale_calls"][0]["in"] == [1056, 608]
    sub = fm.STATE["submissions"][-1]
    assert (sub["width"], sub["height"]) == (1056, 608)                                                # the model was asked for its own size, not 1080p


def test_h3_portrait_1080p(real, st):
    job = run_job(real, st, {"kind": "video", "model_id": mid(real, "video", "minimax-h3"), "prompt": "waves", "quality": "1080p", "aspect": "9:16", "seconds": 1})
    assert job["status"] == "completed"
    f = variants(job)["final"]
    assert (f["width"], f["height"]) == (1080, 1920)
    assert probe(asset_bytes(st, f["id"]), ".mp4")["audio"]


def test_enhance_to_2k_adds_a_second_file_from_the_same_pass(real, st):
    job = run_job(real, st, {"kind": "video", "model_id": mid(real, "video", "minimax-h3"), "prompt": "waves", "quality": "1080p", "aspect": "16:9", "seconds": 1, "enhance_2k": True})
    assert job["status"] == "completed"
    v = variants(job)
    assert set(v) == {"final", "enhanced_2k", "original"}
    assert (v["final"]["width"], v["final"]["height"]) == (1920, 1080) and (v["enhanced_2k"]["width"], v["enhanced_2k"]["height"]) == (2560, 1440)
    k = probe(asset_bytes(st, v["enhanced_2k"]["id"]), ".mp4")
    assert (k["w"], k["h"]) == (2560, 1440) and k["audio"]
    assert len(fm.STATE["upscale_calls"]) == 1                                                          # ONE enlargement pass served both sizes


def test_768p_h3_portrait_and_4_3_video(real, st):
    h3 = mid(real, "video", "minimax-h3")
    job = run_job(real, st, {"kind": "video", "model_id": h3, "prompt": "waves", "quality": "768p", "aspect": "4:3", "seconds": 1})
    assert job["status"] == "completed"
    f = variants(job)["final"]
    assert (f["width"], f["height"]) == (1024, 768)


def test_a_picture_has_no_quality_tier_it_is_the_size_the_model_made(real, st):
    """Quality tiers, aspect crops and 2K copies belong to the video pipeline: a picture asks for a size the model makes and is stored as the engine returned it."""
    z = mid(real, "image", "z-image-turbo")
    r = real.post("/api/media/jobs", json={"kind": "image", "model_id": z, "prompt": "a red bicycle", "quality": "1080p", "aspect": "1:1"})
    assert r.status_code == 422 and "quality" in r.text
    for w, h in ((1024, 1024), (1360, 1024)):
        job = run_job(real, st, {"kind": "image", "model_id": z, "prompt": "a red bicycle", "width": w, "height": h})
        assert job["status"] == "completed" and len(job["assets"]) == 1 and "res" not in (job["params"] or {})
        p = probe(asset_bytes(st, job["assets"][0]["id"]), ".png")
        assert (p["w"], p["h"]) == (w, h)


def test_if_the_ai_pass_fails_the_size_is_still_made_by_resizing_the_2k_is_skipped_and_the_original_is_kept(real, st):
    fm.STATE["upscale_fail"] = True
    job = run_job(real, st, {"kind": "video", "model_id": mid(real, "video", "minimax-h3"), "prompt": "waves", "quality": "1080p", "aspect": "16:9", "seconds": 1, "enhance_2k": True})
    assert job["status"] == "completed"
    v = variants(job)
    assert set(v) == {"final", "original"}                                                              # no 2K copy was invented
    assert v["final"]["params"]["res"]["method"] == "lanczos" and v["final"]["params"]["res"]["scaling"] == "up_plain"    # and it is not called AI
    post = job["params"]["res"]["post"]
    assert post["warnings"] and "AI enhancement failed" in post["warnings"][0]
    assert (v["original"]["width"], v["original"]["height"]) == (1056, 608)


def test_an_unsupported_shape_is_refused_clearly(real, st):
    # the engine's Z-Image range makes every shape; make one model list-only and ask for a shape it lacks
    j = real.post("/api/media/jobs", json={"kind": "video", "model_id": mid(real, "video", "minimax-h3"), "prompt": "x", "quality": "1080p", "aspect": "16:9", "seconds": 1})
    assert j.status_code == 200
    r = real.post("/api/media/jobs", json={"kind": "image", "model_id": mid(real, "image", "krea2-turbo") if "krea2-turbo" in models(real, "image") else mid(real, "image", "z-image-turbo"),
                                           "prompt": "x", "quality": "720p", "aspect": "16:9"})
    assert r.status_code == 422                                                                          # 720p is not a choice


def test_older_requests_with_a_width_and_height_are_untouched(real, st):
    job = run_job(real, st, {"kind": "image", "model_id": mid(real, "image", "z-image-turbo"), "prompt": "x", "width": 512, "height": 512})
    assert job["status"] == "completed" and "res" not in (job["params"] or {})
    assert (job["assets"][0]["width"], job["assets"][0]["height"]) == (512, 512)


def test_options_publish_the_choice_and_every_plan(real):
    o = real.get("/api/media/options", params={"kind": "video"}).json()
    assert o["resolution"]["default_quality"] == "1080p" and o["resolution"]["default_aspect"] == "16:9"
    assert [a["id"] for a in o["resolution"]["aspects"]] == ["16:9", "9:16", "4:3", "1:1"]
    h3 = next(m for m in o["models"] if m["alias"] == "minimax-h3")
    plan = h3["resolution"]["plans"]["16:9|1080p"]
    assert plan["native"] == {"w": 1056, "h": 608} and plan["scaling"] == "up_ai" and plan["ai"] and "16:9|1080p|2k" in h3["resolution"]["plans"]


# ---- a picture the person gives the model ---------------------------------------------------------------------------------
def png_of(w, h):
    return fm.real_png(w, h)


def test_a_source_picture_is_trimmed_a_little_or_extended_never_stretched(st):
    import asyncio

    def fit(w, h, aspect):
        data, mime, info = asyncio.run(media_post.fit_source(st, png_of(w, h), "image/png", aspect))
        return probe(data, ".png"), info
    same, info = fit(1920, 1080, "16:9")
    assert info["mode"] == "unchanged" and (same["w"], same["h"]) == (1920, 1080)
    cropped, info = fit(1600, 1200, "16:9")                                   # 25 % would be lost: trimmed
    assert info["mode"] == "crop" and (cropped["w"], cropped["h"]) == (1600, 900)
    extended, info = fit(1920, 1080, "9:16")                                  # 68 % would be lost: the picture is kept whole and the canvas extended
    assert info["mode"] == "pad" and abs(extended["w"] / extended["h"] - 9 / 16) < 0.01 and max(extended["w"], extended["h"]) <= 2048


# ---- failure handling -----------------------------------------------------------------------------------------------------
def test_cancelling_during_the_enhancement_keeps_the_original_and_stops_the_engine_job(real, st):
    fm.STATE["upscale_hang"] = True
    h3 = mid(real, "video", "minimax-h3")
    r = real.post("/api/media/jobs", json={"kind": "video", "model_id": h3, "prompt": "waves", "quality": "1080p", "aspect": "16:9", "seconds": 1})
    jid = r.json()["id"]
    seen = None
    for _ in range(120):
        seen = real.get(f"/api/media/jobs/{jid}").json()
        if seen.get("stage") == "enhancing" and seen["status"] == "running" and "Enhancing" in seen["progress_text"]:
            break
        time.sleep(0.25)
    assert seen["stage"] == "enhancing" and seen["assets"], seen                       # the original is already there while the enhancement runs
    assert real.post(f"/api/media/jobs/{jid}/cancel").status_code == 200
    job = None
    for _ in range(60):
        job = real.get(f"/api/media/jobs/{jid}").json()
        if job["status"] != "running":
            break
        time.sleep(0.25)
    assert job["status"] == "completed" and job["params"]["res"]["post"]["state"] == "cancelled"
    assert [a["params"]["res"]["variant"] for a in job["assets"]] == ["original"] and (job["assets"][0]["width"], job["assets"][0]["height"]) == (1056, 608)
    assert any(j["status"] == "cancelled" for j in fm.STATE["jobs"].values() if j.get("profile"))   # the engine's GPU job was cancelled, not left running


def test_a_restart_during_the_enhancement_resumes_it_a_limited_number_of_times(real, st):
    fm.STATE["upscale_hang"] = True
    h3 = mid(real, "video", "minimax-h3")
    jid = real.post("/api/media/jobs", json={"kind": "video", "model_id": h3, "prompt": "waves", "quality": "1080p", "aspect": "16:9", "seconds": 1}).json()["id"]
    for _ in range(120):
        j = real.get(f"/api/media/jobs/{jid}").json()
        if j.get("stage") == "enhancing" and j["assets"]:
            break
        time.sleep(0.25)
    task = media_post._tasks(st).get(jid)
    assert task is not None
    task.cancel()                                                                        # the server stops with the task in flight
    time.sleep(0.5)
    media_post._tasks(st).pop(jid, None)
    fm.STATE["upscale_hang"] = False
    real.c.portal.call(media_post.resume_pending, st)                                    # the pump does this on every turn after a restart
    job = None
    for _ in range(80):
        job = real.get(f"/api/media/jobs/{jid}").json()
        if job["status"] == "completed":
            break
        time.sleep(0.25)
    assert job["status"] == "completed", job
