"""Imajutsu pictures are the size the model made: the Quality + Aspect ratio + Enhance to 2K choice (the VIDEO pipeline's resolution stage) was removed from picture
generation. An older project that still carries a ``finish`` keeps opening, the choice is ignored, and no job gets a resolution plan, a stage, a second copy or an AI pass.
Real server, database, vault, disk and ffmpeg; only the engine is a double."""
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


def run(im, finish=None, mode="generate", **spec):
    raise_concurrency(im)
    p = mkproject(im, mode, {"prompt": "a red bicycle on a quiet street", **({"finish": finish} if finish else {}), **spec})
    d = generate(im, p["id"])
    return d, finish_jobs(im, d["jobs"])


@pytest.mark.parametrize("aspect", ["16:9", "1:1", "9:16"])
def test_generate_stores_the_models_own_file_at_its_own_size(im, aspect, osfake):
    d, done = run(im, aspect={"id": aspect, "w": int(aspect.split(":")[0]), "h": int(aspect.split(":")[1])})
    sub = last_submission()["simple"]
    j = done[0]
    assert j["status"] == "completed" and "res" not in (j["params"] or {}) and not j.get("stage")
    assert "finish" not in d["plan"] and (d["plan"]["output"]["width"], d["plan"]["output"]["height"]) == (sub["width"], sub["height"])
    assert len(j["assets"]) == 1 and (j["assets"][0]["width"], j["assets"][0]["height"]) == (sub["width"], sub["height"])
    assert dims(content(im, j["assets"][0]["id"])) == (sub["width"], sub["height"])
    assert osfake.jobs == {}                                                                  # no AI pass, ever, unless the person starts Upscale


def test_an_older_finish_choice_is_ignored_not_applied(im, osfake):
    d, done = run(im, {"quality": "1080p", "aspect": "16:9", "enhance_2k": True})
    sub = last_submission()["simple"]
    j = done[0]
    assert "res" not in (j["params"] or {}) and len(j["assets"]) == 1 and not j.get("stage")
    assert (j["assets"][0]["width"], j["assets"][0]["height"]) == (sub["width"], sub["height"]) and osfake.jobs == {}


def test_every_variation_of_a_batch_is_stored_as_made(im):
    d, done = run(im, count=2)
    assert len(done) == 2 and all(len(j["assets"]) == 1 and "res" not in (j["params"] or {}) for j in done)


def test_the_saved_project_no_longer_carries_a_finish_choice(im):
    p = mkproject(im, "generate", {"prompt": "x", "finish": {"quality": "768p", "aspect": "4:3", "enhance_2k": True}})
    assert p["spec"]["finish"] is None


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


def test_the_plan_endpoint_has_no_finish_block(im):
    p = mkproject(im, "generate", {"prompt": "x"})
    r = im.post(f"/api/imajutsu/projects/{p['id']}/plan", json={})
    assert r.status_code == 200 and "finish" not in r.json()["plan"] and not r.json()["plan"]["output"].get("twok")
