"""Imajutsu with Quality + Aspect ratio (+ Enhance to 2K): the text-to-picture modes use the shared planner and the shared finishing pipeline (media_res / media_post);
every other mode follows its source picture and gets nothing. Real server, database, vault, disk and ffmpeg; only the engine is a double."""
import json
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from . import fake_sarness as fs
from .imajutsu_helpers import content, finish_jobs as _finish_jobs, last_submission, mkproject, png_of, pytestmark_ffmpeg, solid, up, uploaded  # noqa: F401
from .test_imajutsu_generate import generate, raise_concurrency
from .test_imajutsu_upscale_ai import osfake  # noqa: F401  (fixture: OpenSfield's upscale API, in process)

pytestmark = pytestmark_ffmpeg


def finish_jobs(api, ids, tries=200):
    """The scripted engine jobs run to their end, then the finishing step (a background task: enlarge, fit, check, store) is awaited."""
    jobs = _finish_jobs(api, ids)
    for _ in range(tries):
        if all(j["status"] in ("completed", "failed", "cancelled") for j in jobs):
            break
        time.sleep(0.1)
        jobs = [api.get(f"/api/media/jobs/{i}").json() for i in ids]
    return jobs


def dims(data: bytes) -> tuple[int, int]:
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "f.png"
        p.write_bytes(data)
        out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", str(p)], capture_output=True, text=True, check=True).stdout
    v = json.loads(out)["streams"][0]
    return v["width"], v["height"]


def run(im, finish, mode="generate", **spec):
    raise_concurrency(im)
    p = mkproject(im, mode, {"prompt": "a red bicycle on a quiet street", "finish": finish, **spec})
    d = generate(im, p["id"])
    return d, finish_jobs(im, d["jobs"])


def variants(job):
    return {a["params"]["res"]["variant"]: a for a in job["assets"] if (a.get("params") or {}).get("res")}


@pytest.mark.parametrize("aspect,want", [("16:9", (1920, 1080)), ("1:1", (1080, 1080)), ("4:3", (1440, 1080)), ("9:16", (1080, 1920))])
def test_generate_1080p_is_exactly_the_asked_size_and_the_original_is_kept(im, aspect, want):
    d, done = run(im, {"quality": "1080p", "aspect": aspect})
    sub = last_submission()["simple"]
    assert sub["width"] % 16 == 0 and sub["height"] % 16 == 0 and abs(sub["width"] / sub["height"] / (want[0] / want[1]) - 1) <= 0.04      # the model was asked for its own native size
    assert d["plan"]["output"]["width"] == want[0] and d["plan"]["finish"]["plan"]["supported"]
    j = done[0]
    assert j["status"] == "completed" and j["params"]["res"]["quality"] == "1080p" and j["params"]["res"]["aspect"] == aspect
    assert j["params"]["res"]["post"]["state"] in ("done", "none") and j["stage"] == "complete"
    v = variants(j)
    assert dims(content(im, v["final"]["id"])) == want
    if (sub["width"], sub["height"]) != want:
        assert dims(content(im, v["original"]["id"])) == (sub["width"], sub["height"])           # the model's own result is kept as it came out
    assert j["assets"][0]["params"]["res"]["variant"] == "final"


def test_enhance_to_2k_makes_a_second_file_from_one_ai_pass(im, osfake):
    d, done = run(im, {"quality": "1080p", "aspect": "16:9", "enhance_2k": True})
    v = variants(done[0])
    assert dims(content(im, v["final"]["id"])) == (1920, 1080) and dims(content(im, v["enhanced_2k"]["id"])) == (2560, 1440)
    assert v["enhanced_2k"]["params"]["res"]["method"] == "seedvr2" and len(osfake.jobs) == 1 and (osfake.jobs[next(iter(osfake.jobs))]["width"], osfake.jobs[next(iter(osfake.jobs))]["height"]) == ("2560", "1440")


def test_without_the_ai_upscaler_the_2k_copy_is_not_invented_and_the_size_is_made_by_resizing(im):
    d, done = run(im, {"quality": "1080p", "aspect": "16:9", "enhance_2k": True})
    j = done[0]
    v = variants(j)
    assert "enhanced_2k" not in v and dims(content(im, v["final"]["id"])) == (1920, 1080) and v["final"]["params"]["res"]["method"] != "seedvr2"
    assert j["params"]["res"]["post"]["warnings"] and "AI enhancement failed" in j["params"]["res"]["post"]["warnings"][0]


def test_every_variation_of_a_batch_is_brought_to_size(im):
    d, done = run(im, {"quality": "768p", "aspect": "1:1"}, count=2)
    assert len(done) == 2 and all(dims(content(im, variants(j)["final"]["id"])) == (768, 768) for j in done)


def test_the_finish_choice_comes_back_with_the_saved_project(im):
    p = mkproject(im, "generate", {"prompt": "x", "finish": {"quality": "768p", "aspect": "4:3", "enhance_2k": True}})
    assert p["spec"]["finish"] == {"quality": "768p", "aspect": "4:3", "enhance_2k": True}
    bad = im.put(f"/api/imajutsu/projects/{p['id']}", json={"spec": {"mode": "generate", "finish": {"quality": "720p", "aspect": "16:9"}}})
    assert bad.status_code == 422


def test_other_modes_and_iphone_photo_get_no_resolution_block(im):
    raise_concurrency(im)
    p = mkproject(im, "iphone_photo", {"prompt": "a street at night", "finish": {"quality": "1080p", "aspect": "16:9"}})
    d = generate(im, p["id"])
    j = finish_jobs(im, d["jobs"])[0]
    assert "res" not in (j["params"] or {}) and "finish" not in d["plan"] and (j["assets"][0]["width"], j["assets"][0]["height"]) == (d["plan"]["work"]["width"], d["plan"]["work"]["height"])
    src = up(im, png_of(solid(256, 256, (10, 120, 200))))
    pe = mkproject(im, "edit", {"prompt": "make it night", "source_asset": src["id"], "finish": {"quality": "1080p", "aspect": "16:9"}})
    de = generate(im, pe["id"])
    je = finish_jobs(im, de["jobs"])[0]
    assert "res" not in (je["params"] or {}) and "finish" not in de["plan"]


def test_the_plan_endpoint_carries_the_finish_choice(im):
    p = mkproject(im, "generate", {"prompt": "x", "finish": {"quality": "1080p", "aspect": "16:9"}})
    r = im.post(f"/api/imajutsu/projects/{p['id']}/plan", json={})
    assert r.status_code == 200 and r.json()["plan"]["finish"]["quality"] == "1080p"


def test_the_plan_describes_the_asked_file_not_the_2k_copy(im):
    p = mkproject(im, "generate", {"prompt": "x", "finish": {"quality": "768p", "aspect": "9:16", "enhance_2k": True}})
    out = im.post(f"/api/imajutsu/projects/{p['id']}/plan", json={}).json()["plan"]["output"]
    assert (out["width"], out["height"]) == (768, 1366) and out["method"] in ("fit", "trim", "exact") and out["native_output"] and out["twok"] == {"w": 1440, "h": 2560}
