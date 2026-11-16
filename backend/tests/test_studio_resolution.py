"""OpenJutsu Studio with the shared quality + aspect ratio choice: 768p / 1080p in one of four shapes (+ Enhance to 2K) puts the project on the same pipeline as every other
video (media_res + media_post): the plan says how the model's own size becomes the asked-for size, the job carries the ``res`` block, and when the engine's result arrives it
is brought to the exact size, checked with ffprobe, its sound and length kept, the original kept. Other sizes (original, 480p, custom) keep the older behaviour untouched.
The engine double is the scripted OpenJutsu one (fake_sarness); it has no SeedVR2 profile, so the enlargement is plain resizing and must be labelled as such."""
import time

import pytest

from . import fake_sarness as fs
from .studio_helpers import make_video, mkproject, oj_model, pytestmark_ffmpeg, up
from .test_studio_generate import clip, gen, make_spec, pics, refs_of  # noqa: F401  (fixtures)

pytestmark = pytestmark_ffmpeg

SHAPES = {"16:9": (1366, 768), "9:16": (768, 1366), "4:3": (1024, 768), "1:1": (768, 768)}
BIG = {"16:9": (1920, 1080), "9:16": (1080, 1920), "4:3": (1440, 1080), "1:1": (1080, 1080)}


def job_of(api, jid, tries=200):
    j = None
    for _ in range(tries):
        j = api.get(f"/api/media/jobs/{jid}").json()
        if j["status"] in ("completed", "failed", "cancelled"):
            return j
        time.sleep(0.15)
    return j


@pytest.mark.parametrize("aspect", list(SHAPES))
@pytest.mark.parametrize("quality", ["768p", "1080p"])
def test_the_plan_says_how_the_models_size_becomes_the_asked_size(sm, clip, pics, quality, aspect):
    p = mkproject(sm, clip["id"], make_spec(sm, clip, refs_of(pics, 1), frame={"aspect": aspect, "treatment": "crop"}, resolution={"preset": quality}))
    r = sm.post(f"/api/studio/projects/{p['id']}/plan", json={}).json()
    out = r["plan"]["output"] if "plan" in r else r["output"]
    w, h = (SHAPES if quality == "768p" else BIG)[aspect]
    assert (out["requested"]["width"], out["requested"]["height"]) == (w, h)
    fin = out["finish"]
    assert (fin["quality"], fin["aspect"]) == (quality, aspect) and out["note"] == fin["note"]
    assert fin["native_output"] is (fin["scaling"] in ("exact", "trim", "fit"))
    if quality == "1080p":
        assert not fin["native_output"] and "Made at" in fin["note"]                  # never "native" when the file is enlarged
        assert fin["ai"] is False and "AI upscaling" not in fin["note"] and "no new detail" in fin["note"]    # this engine has no SeedVR2: said so, not promised
    else:
        assert fin["native_output"] and "natively" in fin["note"]                     # the double's 768p preset is the model's own size


@pytest.mark.parametrize("res", [{"preset": "original"}, {"preset": "480p"}, {"preset": "custom", "width": 640, "height": 360}])
def test_other_sizes_keep_the_older_behaviour(sm, clip, pics, res):
    p = mkproject(sm, clip["id"], make_spec(sm, clip, refs_of(pics, 1), frame={"aspect": "16:9", "treatment": "crop"}, resolution=res))
    r = sm.post(f"/api/studio/projects/{p['id']}/plan", json={}).json()
    assert "finish" not in (r["plan"]["output"] if "plan" in r else r["output"])
    out = gen(sm, p["id"])
    assert "res" not in (out["job_detail"]["params"] or {})


def test_a_1080p_16_9_job_carries_the_res_block_and_the_2k_choice(sm, clip, pics):
    p = mkproject(sm, clip["id"], make_spec(sm, clip, refs_of(pics, 1), frame={"aspect": "16:9", "treatment": "crop"}, resolution={"preset": "1080p", "enhance_2k": True}))
    out = gen(sm, p["id"])
    res = out["job_detail"]["params"]["res"]
    assert (res["quality"], res["aspect"], res["enhance_2k"]) == ("1080p", "16:9", True) and res["stage"] == "generating"
    assert out["plan"]["output"]["finish"]["twok"] == {"width": 2560, "height": 1440}
    # the engine is asked for a size it works at (its own largest preset), never 1080p
    assert engine_short_edge() <= 768


def engine_short_edge():
    return fs.STATE["profile_submissions"][-1]["inputs"]["short_edge"]


def test_the_result_is_brought_to_the_exact_size_checked_and_the_original_is_kept(sm, clip, pics, tmp_path):
    from .studio_helpers import probe
    p = mkproject(sm, clip["id"], make_spec(sm, clip, refs_of(pics, 1), frame={"aspect": "16:9", "treatment": "crop"}, resolution={"preset": "1080p", "enhance_2k": True}))
    out = gen(sm, p["id"])
    proc = out["plan"]["processing"]
    native = make_video(tmp_path, "native.mp4", w=proc["width"], h=proc["height"], dur=1, fps=24, audio=True)
    fs.make_mp4 = lambda: native                                                         # the engine's finished file: real, with sound
    fs.advance(100)
    j = job_of(sm, out["job"])
    assert j["status"] == "completed", j
    res = j["params"]["res"]
    assert res["stage"] == "complete" and res["post"]["state"] == "done"
    kinds = {a["params"]["res"]["variant"]: a for a in j["assets"] if (a.get("params") or {}).get("res")}
    assert j["assets"][0]["params"]["res"]["variant"] == "final"
    assert (kinds["final"]["width"], kinds["final"]["height"]) == (1920, 1080)
    assert (kinds["original"]["width"], kinds["original"]["height"]) == (proc["width"], proc["height"])
    # this engine has no AI upscaler: the enlargement is plain resizing and says so (whatever 2K file exists must carry the same honest label)
    assert kinds["final"]["params"]["res"]["method"] == "lanczos" and kinds["final"]["params"]["res"]["scaling"] == "up_plain"
    if "enhanced_2k" in kinds:
        assert kinds["enhanced_2k"]["params"]["res"]["method"] == "lanczos" and (kinds["enhanced_2k"]["width"], kinds["enhanced_2k"]["height"]) == (2560, 1440)
    data = sm.get(f"/api/media/assets/{kinds['final']['id']}/content").content
    info = probe(data, tmp_path)
    assert (info["w"], info["h"]) == (1920, 1080) and info["acodec"] == "aac"            # sound kept
    assert abs(info["vdur"] - 1.0) < 0.2


def test_768p_in_the_models_own_size_is_only_trimmed(sm, clip, pics, tmp_path):
    p = mkproject(sm, clip["id"], make_spec(sm, clip, refs_of(pics, 1), frame={"aspect": "16:9", "treatment": "crop"}, resolution={"preset": "768p"}))
    out = gen(sm, p["id"])
    proc = out["plan"]["processing"]
    assert (proc["width"], proc["height"]) == (1376, 768)
    fs.make_mp4 = lambda: make_video(tmp_path, "n.mp4", w=1376, h=768, dur=1, fps=24, audio=True)
    fs.advance(100)
    j = job_of(sm, out["job"])
    assert j["status"] == "completed"
    f = next(a for a in j["assets"] if a["params"]["res"]["variant"] == "final")
    assert (f["width"], f["height"]) == (1366, 768) and f["params"]["res"]["scaling"] == "trim" and f["params"]["res"]["method"] == "trim"


def test_the_plan_promises_ai_only_when_the_engine_has_it():
    from semechka import studio_plan as sp
    src = {"id": "a", "width": 1920, "height": 1080, "duration": 4.0, "rotation": 0, "fps": 24, "audio": True, "mime": "video/mp4"}
    lim = {"resolutions": {"presets": ["480p", "576p", "736p", "768p"], "max_short_edge": 768, "step": 32}}
    spec = {"frame": {"aspect": "16:9", "treatment": "crop"}, "resolution": {"preset": "1080p", "enhance_2k": True}}
    with_ai = sp.plan(src, spec, lim, ai=True)["output"]["finish"]
    no_ai = sp.plan(src, spec, lim, ai=False)["output"]["finish"]
    assert with_ai["ai"] and with_ai["scaling"] == "up_ai" and "AI upscaling" in with_ai["note"] and with_ai["twok"] == {"width": 2560, "height": 1440}
    assert not no_ai["ai"] and no_ai["scaling"] == "up_plain" and "SeedVR2" not in no_ai["note"]
