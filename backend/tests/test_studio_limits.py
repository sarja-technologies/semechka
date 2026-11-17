"""The 'target' is too long. bug (0.13.2): a subject description over the engine's limit is stopped with a plain sentence that names the limit, the length and
what to do, in every entry point, and nothing is cut. Reference to video needs no source video, and takes the engine's nine pictures."""
import pytest

from . import fake_sarness as fs
from .conftest import PW, Api
from .studio_helpers import boot, mkproject, oj_model, profile_entry, pytestmark_ffmpeg, reference_entry, up, make_video, png

pytestmark = pytestmark_ffmpeg

COLORS = ["red", "green", "blue", "yellow", "cyan", "magenta", "orange", "purple", "pink", "brown", "gray", "white"]


@pytest.fixture
def two(app, st, sarness_url):
    api = boot(app, st, sarness_url, [profile_entry(), reference_entry()])
    with api.c:
        yield api


@pytest.fixture
def clip(two, tmp_path):
    return up(two, make_video(tmp_path, dur=6, fps=24, gop=24), "clip.mp4")


@pytest.fixture
def pics(two, tmp_path):
    return [up(two, png(c, w=64 + 2 * i, h=64, d=tmp_path), f"{c}.png") for i, c in enumerate(COLORS)]


def model(api, alias_part):
    return next(m["id"] for m in api.get("/api/media/options", params={"kind": "video"}).json()["models"] if alias_part in m["alias"].lower())


def spec(api, clip, pics, text, mode="subject_replacement", n=1, **kw):
    return {"source_asset": clip["id"], "mode": mode, "model": model(api, "minimax-h3"), "subject": {"text": text, "kind": "person", "box": None, "points": []},
            "references": [{"asset": pics[i]["id"], "active": True, "subject": None, "label": ""} for i in range(n)], **kw}


def gen(api, pid, sp, expect=200):
    r = api.post(f"/api/studio/projects/{pid}/generate", json={"spec": sp, "accept_experimental": True})
    assert r.status_code == expect, r.text
    return r.json()


def test_the_engines_limit_is_published_for_the_page(two):
    c = two.get("/api/studio/capabilities").json()
    sub = next(m for m in c["modes"] if m["id"] == "subject_replacement")["models"][0]
    assert sub["subject_limit"]["max_length"] == 120 and sub["subject_limit"]["keys"] == ["target", "prompt"]
    adv = next(m for m in c["modes"] if m["id"] == "character_replacement")["models"][0]
    assert adv["subject_limit"]["max_length"] == 800


def test_a_description_at_the_limit_runs_and_one_character_more_is_stopped_in_plain_words(two, clip, pics):
    p = mkproject(two, clip["id"])
    ok = "a" * 120
    gen(two, p["id"], spec(two, clip, pics, ok))
    assert fs.STATE["profile_submissions"][-1]["inputs"]["target"] == ok            # sent whole
    before = len(fs.STATE["profile_submissions"])
    r = gen(two, p["id"], spec(two, clip, pics, ok + "b"), expect=422)
    msg = r["detail"]["message"]
    assert "'target'" not in msg and "121 characters" in msg and "up to 120" in msg and "Shorten it by 1" in msg
    assert len(fs.STATE["profile_submissions"]) == before                           # nothing reached the engine
    # the plan says it too, so the page can show it before the button is pressed
    pl = two.post(f"/api/studio/projects/{p['id']}/plan", json={"spec": spec(two, clip, pics, ok + "b")}).json()
    assert any("121 characters" in e for e in pl["plan"]["errors"] if isinstance(e, str)) or "121 characters" in str(pl)


def test_the_composer_and_profile_api_say_which_input_is_too_long(two, clip, pics):
    m = oj_model(two)
    def go(inputs):
        return two.post("/api/media/profile-jobs", data={"model_id": m, "save": "true", "inputs": __import__("json").dumps(inputs), "asset:video": clip["id"], "asset:refs": pics[0]["id"]})
    r = go({"operation": "swap", "prompt": "p" * 501})
    assert r.status_code == 422
    msg = r.json()["detail"]["message"]
    assert msg.startswith("Who is replaced is 501 characters; this takes up to 500.") and "Shorten it by 1" in msg
    r = go({"operation": "swap", "prompt": "the singer", "target": "t" * 121})
    assert r.status_code == 422 and r.json()["detail"]["message"].startswith("What to replace is 121 characters; this takes up to 120.")
    assert go({"operation": "swap", "prompt": "p" * 500, "target": "t" * 120}).status_code == 200      # exactly at the limits


def test_advanced_roles_are_refused_not_truncated(two, clip, pics):
    p = mkproject(two, clip["id"])
    sp = spec(two, clip, pics, "d" * 300, mode="character_replacement", n=4)
    r = gen(two, p["id"], sp, expect=422)
    assert r["detail"]["code"] == "subject_too_long" and "1203 characters" in r["detail"]["message"] and "800" in r["detail"]["message"]


# ---- reference to video: no source video, nine pictures ---------------------------------------------------------------------
def ref_spec(api, pics, n, text="<Picture 1> walks", **kw):
    return {"mode": "reference_to_video", "model": model(api, "reference"), "subject": {"text": "", "kind": "person", "box": None, "points": []},
            "references": [{"asset": pics[i]["id"], "active": True, "subject": None, "label": ""} for i in range(n)],
            "frame": {"aspect": "9:16", "treatment": "crop"}, "resolution": {"preset": "480p"}, "settings": {"prompt": text, "seconds": 3, **kw}}


def test_reference_to_video_needs_no_source_video_and_sends_nine_pictures_in_order(two, pics):
    r = two.post("/api/studio/projects", json={"title": "my refs"})
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["source_asset"] is None and p["source"] is None
    out = gen(two, p["id"], ref_spec(two, pics, 9))
    sub = fs.STATE["profile_submissions"][-1]
    i = sub["inputs"]
    assert sub["profile"] == "openjutsu-reference-video" and "video" not in i and i["prompt"] == "<Picture 1> walks"
    assert i["aspect"] == "9:16" and i["seconds"] == 3 and i["resolution"] == "480p"
    assert [fs.STATE["uploads"][u] for u in i["refs"]] == [fs.STATE["uploads"][u] for u in i["refs"]] and len(i["refs"]) == 9
    names = [f["name"] for f in sub["files"]["refs"]]
    assert names == [f"{c}.png" for c in COLORS[:9]]                                  # Image 1 .. Image 9, the order shown
    assert out["prepared_asset"] is None and [x["asset"] for x in out["accounting"]["sent_to_engine"]] == [x["id"] for x in pics[:9]]
    assert out["plan"]["no_video"] is True and out["plan"]["processing"]["short_edge"] == 480


def test_a_tenth_picture_is_listed_as_not_used_by_the_studio_and_refused_by_the_composer_path(two, pics):
    p = two.post("/api/studio/projects", json={}).json()
    out = gen(two, p["id"], ref_spec(two, pics, 10))
    assert len(out["accounting"]["sent_to_engine"]) == 9 and out["accounting"]["not_used"][0]["asset"] == pics[9]["id"]
    assert "up to 9" in out["accounting"]["not_used"][0]["reason"] or "9 picture" in out["accounting"]["not_used"][0]["reason"]
    m = model(two, "reference")
    form = {"model_id": m, "save": "true", "inputs": '{"prompt": "x"}'}
    r = two.post("/api/media/profile-jobs", data=form, files=[("asset:refs", (None, x["id"])) for x in pics[:10]])
    assert r.status_code == 422 and "up to 9 pictures" in r.json()["detail"]["message"] and "10 are attached" in r.json()["detail"]["message"]
    r = two.post("/api/media/profile-jobs", data=form, files=[("asset:refs", (None, x["id"])) for x in pics[:9]])
    assert r.status_code == 200, r.text


def test_a_mode_that_needs_a_video_still_asks_for_one(two, pics):
    p = two.post("/api/studio/projects", json={}).json()
    sp = ref_spec(two, pics, 1)
    sp.update(mode="subject_replacement", model=model(two, "minimax-h3"))
    r = gen(two, p["id"], sp, expect=422)
    assert "source video" in r["detail"]["message"]
