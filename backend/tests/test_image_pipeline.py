"""The picture pipeline is its own thing: a picture is the file the model made, at a size the model makes, with only the settings the model supports.

Nothing in a picture request is video (length, frame rate, interpolation, prompt override, attachment roles) and nothing is post-processing (quality tier, 2K copy,
AI enlarging, sharpening). The first group below checks the planner on the engine's REAL model limits; the second runs a picture through the real app, database, vault and
disk against the engine double and compares the stored bytes with the bytes the engine returned; the third checks that every video-only or post-processing field is
refused by name, on every entry point."""
import json
from pathlib import Path

import pytest
from semechka import imajutsu_pix as pix
from semechka import media_image

from . import fake_spark_media as fm
from .test_media_res import asset_bytes, mid, probe, real, run_job  # noqa: F401  (fixtures and helpers)
from .test_spark_media_adapter import models, sp, spark_url  # noqa: F401  (fixtures)

CAPS = json.loads((Path(__file__).parent / "fixtures" / "spark_media_caps.json").read_text())
IMAGE_MODELS = [m for m in CAPS["models"] if m["kind"] == "image"]


def info_of(m: dict) -> dict:
    return {"modes": m["modes"], "limits": m["limits"], "defaults": m.get("defaults") or {}, "negative_prompt": bool(m.get("negative_prompt")),
            "schedulers": m.get("schedulers") or [], "speed_switch": bool(m.get("speed_switch"))}


# ---- the planner, on the real catalog -------------------------------------------------------------------------------------
@pytest.mark.parametrize("m", IMAGE_MODELS, ids=lambda m: m["id"])
def test_every_offered_size_is_a_size_the_model_really_makes(m):
    info = info_of(m)
    opts = media_image.options(info)
    sizes = opts["sizes"]["sizes"]
    pol = opts["sizes"]["policy"]
    if pol == "source":
        assert sizes == [] and opts["sizes"]["follows_source"]
        return
    assert sizes, f"{m['id']} offers no size"
    for z in sizes:
        got = media_image.validate_params(m["id"], info, {"prompt": "x", "width": z["w"], "height": z["h"]})
        assert (got["width"], got["height"]) == (z["w"], z["h"])
        assert not {"quality", "aspect", "_res", "frames", "fps", "seconds"} & set(got)       # exactly what the engine is sent, nothing of video or post-processing


def test_a_listed_size_model_offers_exactly_its_own_list_and_refuses_another_size():
    krea = next(m for m in IMAGE_MODELS if m["id"] == "krea2-turbo")
    o = media_image.options(info_of(krea))["sizes"]
    assert o["policy"] == "list" and {(s["w"], s["h"]) for s in o["sizes"]} == {tuple(x) for x in krea["limits"]["sizes"]}
    with pytest.raises(media_image.ImageParamError, match="makes only these sizes"):
        media_image.validate_params("krea2-turbo", info_of(krea), {"prompt": "x", "width": 1000, "height": 1000})


def test_settings_are_offered_only_when_the_model_publishes_them():
    z = next(m for m in IMAGE_MODELS if m["id"] == "z-image-turbo")
    c = media_image.controls(info_of(z))
    assert c["negative_prompt"] is False and c["steps"] is None and c["guidance"] is None and c["schedulers"] == [] and c["seed"] is True
    q = next(m for m in IMAGE_MODELS if m["id"] == "qwen-image-2512")
    assert media_image.controls(info_of(q))["steps"] == [1, 100]
    with pytest.raises(media_image.ImageParamError, match="does not use a negative prompt"):
        media_image.validate_params("z-image-turbo", info_of(z), {"prompt": "x", "width": 1024, "height": 1024, "negative_prompt": "blurry"})
    with pytest.raises(media_image.ImageParamError, match="scheduler"):
        media_image.validate_params("z-image-turbo", info_of(z), {"prompt": "x", "width": 1024, "height": 1024, "scheduler": "euler"})


@pytest.mark.parametrize("field,value", [("quality", "1080p"), ("aspect", "16:9"), ("enhance_2k", True), ("upscale", 2), ("sharpen", True), ("restore", True), ("enhance", True),
                                          ("seconds", 5), ("frames", 33), ("fps", 24), ("output_fps", 60), ("prompt_override", True), ("media_attachments", [{"id": "ma_x", "role": "subject"}])])
def test_a_picture_request_with_a_video_or_post_processing_field_is_refused_by_name(field, value):
    z = next(m for m in IMAGE_MODELS if m["id"] == "z-image-turbo")
    with pytest.raises(media_image.ImageParamError) as e:
        media_image.validate_params("z-image-turbo", info_of(z), {"prompt": "x", "width": 1024, "height": 1024, field: value})
    assert field in str(e.value)
    assert "Upscale" in str(e.value) or "video setting" in str(e.value)       # and says what to do instead


def test_false_and_empty_values_are_not_a_request():
    z = next(m for m in IMAGE_MODELS if m["id"] == "z-image-turbo")
    got = media_image.validate_params("z-image-turbo", info_of(z), {"prompt": "x", "width": 1024, "height": 1024, "enhance_2k": False, "quality": None, "media_attachments": []})
    assert got["width"] == 1024


# ---- end to end: the file the engine returned is the picture -------------------------------------------------------------
def test_a_picture_is_stored_exactly_as_the_engine_returned_it(real, st):
    z = mid(real, "image", "z-image-turbo")
    fm.STATE["upscale_calls"].clear()
    job = run_job(real, st, {"kind": "image", "model_id": z, "prompt": "a blurry out-of-focus street at night, heavy film grain", "width": 1344, "height": 768})
    assert job["status"] == "completed", job
    assert "res" not in (job["params"] or {}) and not job.get("stage")                      # no resolution plan, no stage: nothing was ever scheduled after the model
    assert len(job["assets"]) == 1
    a = job["assets"][0]
    assert (a["width"], a["height"]) == (1344, 768) and "res" not in (a.get("params") or {})
    sub = fm.STATE["submissions"][-1]
    assert (sub["width"], sub["height"]) == (1344, 768)
    assert not {"quality", "aspect", "frames", "fps", "seconds", "upscale"} & set(sub)       # the engine got a picture request, not a video one
    engine_bytes = fm.real_png(1344, 768)             # the double renders this exact file (deterministic); it frees its copy once Semechka has fetched it
    assert asset_bytes(st, a["id"]) == engine_bytes                                          # byte for byte
    assert fm.STATE["upscale_calls"] == []                                                   # no AI pass was asked for
    p = probe(asset_bytes(st, a["id"]), ".png")
    assert (p["w"], p["h"]) == (1344, 768)


def test_the_picture_prompt_reaches_the_engine_word_for_word(real, st):
    words = "soft focus, out of focus background, noisy, slightly underexposed, motion blur on the hand"
    job = run_job(real, st, {"kind": "image", "model_id": mid(real, "image", "z-image-turbo"), "prompt": words, "width": 1024, "height": 1024})
    assert job["status"] == "completed"
    assert fm.STATE["submissions"][-1]["prompt"] == words
    assert "negative_prompt" not in fm.STATE["submissions"][-1]                                # no negative prompt is invented (it would fight intentional blur or noise)


def test_the_picture_route_and_the_generic_route_are_the_same_pipeline(real, st):
    z = mid(real, "image", "z-image-turbo")
    r = real.post("/api/media/image-jobs", json={"model_id": z, "prompt": "x", "width": 512, "height": 512})
    assert r.status_code == 200, r.text
    r2 = real.post("/api/media/jobs", json={"kind": "image", "model_id": z, "prompt": "x", "width": 512, "height": 512})
    assert r2.status_code == 200, r2.text


@pytest.mark.parametrize("route", ["/api/media/jobs", "/api/media/image-jobs"])
@pytest.mark.parametrize("extra", [{"quality": "1080p", "aspect": "16:9"}, {"quality": "2K"}, {"enhance_2k": True}, {"seconds": 5}, {"output_fps": 60}, {"frames": 25, "fps": 24},
                                   {"prompt_override": True}, {"nonsense": 1}])
def test_the_http_entry_points_refuse_video_and_post_processing_fields(real, st, route, extra):
    z = mid(real, "image", "z-image-turbo")
    r = real.post(route, json={"kind": "image", "model_id": z, "prompt": "x", "width": 512, "height": 512, **extra})
    assert r.status_code == 422, r.text
    msg = json.dumps(r.json())
    assert next(iter(extra)) in msg


def test_a_batch_of_pictures_refuses_video_settings(real, st):
    z = mid(real, "image", "z-image-turbo")
    r = real.post("/api/media/batch", json={"kind": "image", "model_id": z, "items": [{"prompt": "a"}], "quality": "1080p"})
    assert r.status_code == 422 and "quality" in json.dumps(r.json())
    ok = real.post("/api/media/batch", json={"kind": "image", "model_id": z, "items": [{"prompt": "a"}, {"prompt": "b", "seed": 3}]})
    assert ok.status_code == 200, ok.text


def test_options_publish_sizes_and_settings_for_pictures_and_tiers_only_for_video(real):
    img = real.get("/api/media/options", params={"kind": "image"}).json()
    assert img["resolution"] is None
    for m in img["models"]:
        assert m["resolution"] is None and "duration" not in m
        if not m.get("profile"):
            assert "sizes" in m["image"] and "controls" in m["image"]
    vid = real.get("/api/media/options", params={"kind": "video"}).json()
    assert vid["resolution"]["default_quality"] == "1080p"
    h3 = next(m for m in vid["models"] if m["alias"] == "minimax-h3")
    assert h3["resolution"] and "image" not in h3                                              # the video pipeline is untouched


def test_video_still_takes_quality_and_length(real, st):
    job = run_job(real, st, {"kind": "video", "model_id": mid(real, "video", "minimax-h3"), "prompt": "waves", "quality": "768p", "aspect": "16:9", "seconds": 1})
    assert job["status"] == "completed", job
    assert job["params"]["res"]["quality"] == "768p"


# ---- the manual upscale does not sharpen unless asked to ---------------------------------------------------------------------
def test_plain_scaling_adds_no_sharpening_unless_it_is_switched_on(tmp_path):
    src = tmp_path / "in.png"
    src.write_bytes(fm.real_png(320, 180))
    plain = pix.lanczos_unsharp(src, pix.demuxer_of("image/png"), 1, 640, 360, "png")
    sharp = pix.lanczos_unsharp(src, pix.demuxer_of("image/png"), 1, 640, 360, "png", sharpen=True)
    assert plain != sharp
    ref = tmp_path / "ref.png"
    import subprocess
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(src), "-vf", "scale=640:360:flags=lanczos", "-frames:v", "1", "-map_metadata", "-1", "-c:v", "png",
                    "-compression_level", "6", str(ref)], check=True)
    assert plain == ref.read_bytes()                                                          # by default: the resize and nothing else
    assert probe(plain, ".png")["w"] == 640
