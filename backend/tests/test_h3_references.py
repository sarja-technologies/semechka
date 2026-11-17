"""MiniMax H3 reference-to-video through every entry point (docs/H3_MULTI_REFERENCE.md): the media API, the conversation, Work Mode and the OpenJutsu
profile. The engine is the Spark double (fake_spark_media.py, which publishes the 0.13.2 contract when ``h3_refs`` is set). The assertion that matters is
the engine's RECORD of what it received: the sha256 of every uploaded picture, in order, for every job."""
import hashlib

import pytest

from . import fake_spark_media as fm
from .test_chat_engine import png, upload
from .test_spark_media_adapter import models, sp, spark_url  # noqa: F401  (fixtures)


def pics(n):
    """n DIFFERENT pictures (different sizes, so different bytes)."""
    return [png(3 + i, 2 + i) for i in range(n)]


def sha(b):
    return hashlib.sha256(b).hexdigest()


@pytest.fixture
def h3(sp):
    fm.STATE["h3_refs"] = 9
    from semechka.routers.setup import ensure_setup_token  # noqa: F401
    b = sp.get("/api/admin/backends").json()[0]["id"]
    assert sp.post(f"/api/admin/backends/{b}/sync").status_code in (200, 202)
    return sp


def library(api, data, name):
    r = api.post("/api/media/uploads", params={"name": name}, content=data, headers={"content-type": "application/octet-stream"})
    assert r.status_code in (200, 201), r.text
    return r.json()["id"]


def attachment(api, data, name):
    r = upload(api, name, data)
    assert r.status_code in (200, 201), r.text
    return r.json()["id"]


def conv(api, model_id):
    return api.post("/api/chat/conversations", json={"model_id": model_id}).json()["id"]


def last_sub():
    return fm.STATE["submissions"][-1]


def finish(api, jid, tries=12):
    for _ in range(tries):
        j = api.get(f"/api/media/jobs/{jid}").json()
        if j["status"] in ("completed", "failed", "cancelled"):
            return j
    return j


def test_the_published_limits_are_nine_for_reference_to_video_and_one_for_a_first_frame(h3):
    m = models(h3, "video")["minimax-h3"]
    assert m["ref_cap"] == 9 and m["references"] == 9 and m["mode_pictures"]["r2v"] == 9 and m["mode_pictures"]["i2v"] == 1
    assert models(h3, "video")["ltx-2.3"]["ref_cap"] == 0


@pytest.mark.parametrize("n", [1, 2, 4, 9])
def test_media_api_sends_every_reference_in_order(h3, n):
    m = models(h3, "video")["minimax-h3"]
    data = pics(n)
    ids = [library(h3, d, f"r{i}.png") for i, d in enumerate(data)]
    r = h3.post("/api/media/jobs", json={"kind": "video", "model_id": m["id"], "prompt": "<Picture 1> meets Image 2", "width": 864, "height": 480, "seconds": 5.167, "references": ids})
    assert r.status_code == 200, r.text
    sub = last_sub()
    assert "start_image" not in sub and sub["model"] == "minimax-h3"
    assert sub["_refs_sha"] == [sha(d) for d in data]                       # all n, the same bytes, the same order
    assert [x["asset"] for x in r.json()["params"]["references"]] == ids        # the job remembers which library picture was Image N
    assert [x["image"] for x in r.json()["params"]["references"]] == list(range(1, n + 1))
    assert finish(h3, r.json()["id"])["status"] == "completed"


def test_reordering_changes_what_the_engine_receives_and_a_removed_picture_is_not_sent(h3):
    m = models(h3, "video")["minimax-h3"]
    data = pics(4)
    ids = [library(h3, d, f"r{i}.png") for i, d in enumerate(data)]
    order = [ids[2], ids[0], ids[3]]                                          # one removed (ids[1]), the rest reordered
    r = h3.post("/api/media/jobs", json={"kind": "video", "model_id": m["id"], "prompt": "x", "width": 864, "height": 480, "seconds": 5.167, "references": order})
    assert r.status_code == 200, r.text
    assert last_sub()["_refs_sha"] == [sha(data[2]), sha(data[0]), sha(data[3])]


def test_more_than_the_model_takes_is_refused_not_dropped(h3):
    m = models(h3, "video")["minimax-h3"]
    ids = [library(h3, d, f"r{i}.png") for i, d in enumerate(pics(10))]
    before = len(fm.STATE["submissions"])
    r = h3.post("/api/media/jobs", json={"kind": "video", "model_id": m["id"], "prompt": "x", "width": 864, "height": 480, "seconds": 5.167, "references": ids})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "too_many_pictures" and "at most 9" in r.json()["detail"]["message"]
    assert len(fm.STATE["submissions"]) == before                             # nothing reached the engine


def test_a_model_without_reference_to_video_refuses_pictures(h3):
    ltx = models(h3, "video")["ltx-2.3"]
    i = library(h3, pics(1)[0], "a.png")
    r = h3.post("/api/media/jobs", json={"kind": "video", "model_id": ltx["id"], "prompt": "x", "width": 768, "height": 512, "references": [i]})
    assert r.status_code == 422 and "cannot use reference" in r.json()["detail"]["message"]


def test_a_library_item_that_is_not_a_picture_is_refused(h3):
    m = models(h3, "video")["minimax-h3"]
    r = h3.post("/api/media/jobs", json={"kind": "video", "model_id": m["id"], "prompt": "x", "width": 864, "height": 480, "seconds": 5.167, "references": ["ma_doesnotexist"]})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "asset_missing"


def test_an_engine_that_still_takes_two_is_asked_for_no_more(sp):
    """The 0.13.1 engine publishes references 2: the same code refuses a third picture with that engine's number."""
    m = models(sp, "video")["minimax-h3"]
    assert m["ref_cap"] == 2
    ids = [library(sp, d, f"r{i}.png") for i, d in enumerate(pics(3))]
    r = sp.post("/api/media/jobs", json={"kind": "video", "model_id": m["id"], "prompt": "x", "width": 864, "height": 480, "seconds": 5.167, "references": ids})
    assert r.status_code == 422 and "at most 2" in r.json()["detail"]["message"]


# ---- the conversation (a Sarness-protocol double with a chat model; its video model is given reference-to-video here) ---------------------
from . import fake_sarness as fs  # noqa: E402
from .test_media import model_id as _model_id  # noqa: E402


@pytest.fixture
def ref_mo(mo):
    clip = next(m for m in fs.MODELS if m["id"] == "fake-clip")
    was = dict(clip["capabilities"])
    clip["capabilities"] = {**was, "modes": ["t2v", "i2v", "r2v"], "references": 9}
    bid = mo.get("/api/admin/backends").json()[0]["id"]
    assert mo.post(f"/api/admin/backends/{bid}/sync").status_code in (200, 202)
    yield mo
    clip["capabilities"] = was


def cconv(api):
    d = api.get("/api/models/catalog", params={"operation": "text"}).json()["default"]
    return api.post("/api/chat/conversations", json={"model_id": d}).json()["id"]


def cgen(api, cid, prompt, **kw):
    return api.post(f"/api/chat/conversations/{cid}/generate",
                    json={"operation": "video", "content": prompt, "model_id": _model_id(api, "video"),
                          "media": {"width": 512, "height": 320, "frames": 17, "fps": 16, "steps": 20}, **kw})


def got():
    """What the engine received in the last job: the bytes of every extra_references picture, in order."""
    sub = fs.STATE["submissions"][-1]
    return sub, [fs.STATE["uploads"][u] for u in sub.get("extra_references", [])]


def test_two_or_more_attached_pictures_are_all_references_in_the_order_shown(ref_mo):
    cid = cconv(ref_mo)
    data = pics(5)
    atts = [attachment(ref_mo, d, f"p{i}.png") for i, d in enumerate(data)]
    r = cgen(ref_mo, cid, "Image 1 and <Picture 2> together", attachments=atts)
    assert r.status_code == 200, r.text
    sub, received = got()
    assert "start_image" not in sub and received == data               # all five, the same bytes, the same order
    meta = r.json()["message"]["meta"]
    assert meta["refs"] == atts and meta["ref_mode"] is True and "source" not in meta
    assert finish(ref_mo, r.json()["message"]["media"]["id"])["status"] == "completed"


def test_the_order_of_the_references_field_wins(ref_mo):
    cid = cconv(ref_mo)
    data = pics(3)
    atts = [attachment(ref_mo, d, f"p{i}.png") for i, d in enumerate(data)]
    r = cgen(ref_mo, cid, "x", attachments=atts, references=[atts[2], atts[0], atts[1]])
    assert r.status_code == 200, r.text
    assert got()[1] == [data[2], data[0], data[1]]


def test_one_reference_can_be_chosen_explicitly_and_one_plain_picture_stays_a_first_frame(ref_mo):
    cid = cconv(ref_mo)
    data = pics(1)[0]
    a = attachment(ref_mo, data, "only.png")
    r = cgen(ref_mo, cid, "x", attachments=[a], references=[a])
    assert r.status_code == 200 and got()[1] == [data] and "start_image" not in got()[0]
    finish(ref_mo, r.json()["message"]["media"]["id"])
    r = cgen(ref_mo, cid, "x", attachments=[a])                                  # the single-picture animation is unchanged
    sub = got()[0]
    assert r.status_code == 200 and sub["start_image"] in fs.STATE["uploads"] and "extra_references" not in sub and r.json()["message"]["meta"]["source"] == a
    finish(ref_mo, r.json()["message"]["media"]["id"])
    r = cgen(ref_mo, cid, "words only")                                          # and so is text to video
    assert r.status_code == 200 and "start_image" not in got()[0] and "extra_references" not in got()[0]


def test_a_first_frame_and_references_cannot_be_mixed(ref_mo):
    cid = cconv(ref_mo)
    a, b = (attachment(ref_mo, d, f"p{i}.png") for i, d in enumerate(pics(2)))
    before = len(fs.STATE["submissions"])
    r = cgen(ref_mo, cid, "x", attachments=[a, b], source_id=a, references=[b])
    assert r.status_code == 422 and "cannot be combined" in r.json()["detail"]["message"]
    assert len(fs.STATE["submissions"]) == before


def test_ten_pictures_are_refused_with_a_number_not_trimmed(ref_mo):
    cid = cconv(ref_mo)
    atts = [attachment(ref_mo, d, f"p{i}.png") for i, d in enumerate(pics(10))]
    before = len(fs.STATE["submissions"])
    r = cgen(ref_mo, cid, "x", references=atts[:10])
    assert r.status_code == 422 and "at most 9" in r.json()["detail"]["message"], r.text
    assert len(fs.STATE["submissions"]) == before


def test_several_pictures_for_a_model_without_reference_to_video_are_refused_not_dropped(mo):
    cid = cconv(mo)
    a, b = (attachment(mo, d, f"p{i}.png") for i, d in enumerate(pics(2)))
    before = len(fs.STATE["submissions"])
    r = cgen(mo, cid, "x", attachments=[a, b])
    assert r.status_code == 422 and "cannot use reference" in r.json()["detail"]["message"]
    assert len(fs.STATE["submissions"]) == before


def test_regenerate_sends_the_same_references_in_the_same_order(ref_mo):
    cid = cconv(ref_mo)
    data = pics(3)
    atts = [attachment(ref_mo, d, f"p{i}.png") for i, d in enumerate(data)]
    r = cgen(ref_mo, cid, "x", attachments=atts)
    assert r.status_code == 200, r.text
    mid = r.json()["message"]["id"]
    finish(ref_mo, r.json()["message"]["media"]["id"])
    r2 = ref_mo.post(f"/api/chat/conversations/{cid}/generate", json={"mode": "regenerate", "parent_id": mid, "model_id": _model_id(ref_mo, "video")})
    assert r2.status_code == 200, r2.text
    assert got()[1] == data
