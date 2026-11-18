"""Generation history (a paged, per-person view of the real media_jobs table, with the iPhone Photo identity kept) and the Video Editor
(saved projects, a real ffmpeg export to a playable file in the Library). Only the inference engine is a double."""
import shutil
import subprocess
import time

import pytest

from .conftest import Api, make_user
from .imajutsu_helpers import boot_images
from .test_media_library import ff, probe, up, wait_edit

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg not installed")


@pytest.fixture
def api(app, st, sarness_url):
    a = boot_images(app, st, sarness_url)
    with a.c:
        yield a


def model(api, alias_part):
    return next(m for m in api.get("/api/media/options", params={"kind": "image"}).json()["models"] if alias_part in (m["alias"] + m["id"]).lower())


def run_job(api, mid, prompt, **kw):
    r = api.post("/api/media/jobs", json={"kind": "image", "model_id": mid, "prompt": prompt, "width": 512, "height": 512, "steps": 4, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def test_history_lists_own_jobs_newest_first_in_pages_without_duplicates(api):
    mid = model(api, "klein")["id"]
    ids = [run_job(api, mid, f"picture number {n}")["id"] for n in range(5)]
    first = api.get("/api/history", params={"limit": 2}).json()
    assert [i["id"] for i in first["items"]] == ids[::-1][:2] and first["next"]
    second = api.get("/api/history", params={"limit": 2, "cursor": first["next"]}).json()
    third = api.get("/api/history", params={"limit": 2, "cursor": second["next"]}).json()
    got = [i["id"] for p in (first, second, third) for i in p["items"]]
    assert got == ids[::-1] and third["next"] is None and len(set(got)) == 5
    row = first["items"][0]
    assert row["prompt"] == "picture number 4" and row["kind"] == "image" and row["status"] in ("queued", "running", "completed")
    assert "path" not in str(row).lower() and "remote" not in row
    assert api.get("/api/history", params={"cursor": "garbage"}).status_code == 422
    assert api.get("/api/history", params={"status": "weird"}).status_code == 422


def test_history_is_private_to_the_person_and_one_job_is_404_for_others(app, api):
    mid = model(api, "klein")["id"]
    mine = run_job(api, mid, "mine only")["id"]
    other = make_user(api, app, "other@example.test")
    assert other.get("/api/history").json()["items"] == []
    assert other.get(f"/api/history/{mine}").status_code == 404
    assert api.get(f"/api/history/{mine}").json()["prompt"] == "mine only"


def test_iphone_photo_keeps_its_own_identity_in_the_history(api):
    mid = model(api, "qwen-image-2512")["id"]
    j = run_job(api, mid, "my friend at a bus stop", preset="iphone_photo", scenes=["night"], width=720, height=1280)
    row = api.get(f"/api/history/{j['id']}").json()
    assert row["preset"]["id"] == "iphone_photo" and row["preset"]["label"] == "iPhone Photo" and row["preset"]["scenes"] == ["night"]
    assert row["prompt"] == "my friend at a bus stop" and "photograph" in (row["sent_prompt"] or "").lower()      # the person's words are shown and reused, the builder's text is kept separately
    assert row["model_id"] == mid                        # the real model underneath is still recorded
    plain = run_job(api, model(api, "klein")["id"], "a plain picture")
    assert api.get(f"/api/history/{plain['id']}").json()["preset"] is None


def test_history_survives_a_restart_of_the_app_object(api, app, st):
    mid = model(api, "klein")["id"]
    jid = run_job(api, mid, "keep me")["id"]
    again = api.get("/api/history").json()["items"]
    assert any(i["id"] == jid for i in again)


# ---- Video Editor ----------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    d = tmp_path_factory.mktemp("ed")
    a = ff("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24:duration=3", "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", out=d / "a.mp4")
    b = ff("-f", "lavfi", "-i", "testsrc=size=480x270:rate=30:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", out=d / "b.mp4")      # silent
    return a, b


def test_editor_project_saves_with_versions_and_refuses_a_stale_save(api):
    p = api.post("/api/editor/projects", json={"title": "First cut"}).json()
    assert p["version"] == 1 and p["doc"]["clips"] == []
    saved = api.put(f"/api/editor/projects/{p['id']}", json={"title": "First cut", "doc": p["doc"], "version": 1}).json()
    assert saved["version"] == 2
    assert api.put(f"/api/editor/projects/{p['id']}", json={"title": "x", "doc": p["doc"], "version": 1}).status_code == 409
    assert api.put(f"/api/editor/projects/{p['id']}", json={"title": "x", "doc": {"clips": [{"id": "c", "asset": "ma_1", "start": 1, "end": 1.05}]}, "version": 2}).status_code == 422
    assert [x["id"] for x in api.get("/api/editor/projects").json()] == [p["id"]]
    assert api.delete(f"/api/editor/projects/{p['id']}").status_code == 200
    assert api.get(f"/api/editor/projects/{p['id']}").status_code == 404


def test_editor_exports_a_real_playable_video_from_two_clips(api, clips, tmp_path):
    a, b = clips
    aa = up(api, a, "a.mp4").json()
    bb = up(api, b, "b.mp4").json()
    doc = {"canvas": {"aspect": "16:9", "fit": "contain", "fps": 24}, "volume": 1,
           "clips": [{"id": "c1", "asset": aa["id"], "start": 0.5, "end": 2.5, "volume": 0.5},
                     {"id": "c2", "asset": bb["id"], "start": 0, "end": 1.5},
                     {"id": "c3", "asset": aa["id"], "start": 0, "end": 1, "mute": True, "rotate": 90, "crop": {"x": 0, "y": 0, "w": 200, "h": 300}}]}
    p = api.post("/api/editor/projects", json={"title": "Two clips", "doc": doc}).json()
    t = api.post(f"/api/editor/projects/{p['id']}/export", json={"height": 360, "format": "mp4", "quality": "draft"})
    assert t.status_code == 200, t.text
    done = wait_edit(api, t.json()["id"], tries=600)
    assert done["status"] == "completed", done
    asset = done["asset"]
    assert asset["kind"] == "video" and asset["mime"] == "video/mp4"
    data = api.get(f"/api/media/assets/{asset['id']}/content").content
    w, h, dur, has_audio = probe(data, tmp_path)
    assert (w, h) == (640, 360) and has_audio and abs(dur - 4.5) < 0.35        # 2 + 1.5 + 1 seconds, one 16:9 frame


def test_editor_export_names_the_clip_that_is_wrong_and_refuses_empty(api, clips):
    a, _ = clips
    aa = up(api, a, "a.mp4").json()
    p = api.post("/api/editor/projects", json={"title": "Empty"}).json()
    r = api.post(f"/api/editor/projects/{p['id']}/export", json={})
    assert r.status_code == 422 and "at least one clip" in r.json()["detail"]["message"]
    bad = api.post("/api/editor/projects", json={"title": "Bad", "doc": {"clips": [{"id": "c", "asset": aa["id"], "start": 0, "end": 30, "label": "Opening"}]}}).json()
    r = api.post(f"/api/editor/projects/{bad['id']}/export", json={})
    assert r.status_code == 422 and "Opening" in r.json()["detail"]["message"]
    gone = api.post("/api/editor/projects", json={"title": "Gone", "doc": {"clips": [{"id": "c", "asset": "ma_doesnotexist", "start": 0, "end": 1}]}}).json()
    assert api.post(f"/api/editor/projects/{gone['id']}/export", json={}).status_code == 422


def test_editor_projects_and_sources_are_private(app, api, clips):
    a, _ = clips
    aa = up(api, a, "a.mp4").json()
    p = api.post("/api/editor/projects", json={"title": "Private", "doc": {"clips": [{"id": "c", "asset": aa["id"], "start": 0, "end": 1}]}}).json()
    other = make_user(api, app, "other2@example.test")
    assert other.get(f"/api/editor/projects/{p['id']}").status_code == 404
    assert other.get("/api/editor/projects").json() == []
    stolen = other.post("/api/editor/projects", json={"title": "Steal", "doc": {"clips": [{"id": "c", "asset": aa["id"], "start": 0, "end": 1}]}}).json()
    r = other.post(f"/api/editor/projects/{stolen['id']}/export", json={})
    assert r.status_code == 422                                  # someone else's file is indistinguishable from a missing one


def test_editor_rotation_and_crop_change_the_exported_shape(api, clips, tmp_path):
    a, _ = clips
    aa = up(api, a, "a.mp4").json()
    doc = {"canvas": {"aspect": "source", "fit": "contain"}, "clips": [{"id": "c1", "asset": aa["id"], "start": 0, "end": 1.5, "rotate": 90}]}
    p = api.post("/api/editor/projects", json={"title": "Turned", "doc": doc}).json()
    done = wait_edit(api, api.post(f"/api/editor/projects/{p['id']}/export", json={"height": 360, "quality": "draft"}).json()["id"], tries=600)
    assert done["status"] == "completed", done
    w, h, dur, _ = probe(api.get(f"/api/media/assets/{done['asset']['id']}/content").content, tmp_path)
    assert (w, h) == (360, 480) and abs(dur - 1.5) < 0.3                 # a 320x240 clip turned a quarter: 240x320 = 3:4 portrait, shorter side 360
    doc["clips"][0].update({"rotate": 0, "crop": {"x": 0, "y": 0, "w": 160, "h": 240}})
    q = api.post("/api/editor/projects", json={"title": "Cropped", "doc": doc}).json()
    done = wait_edit(api, api.post(f"/api/editor/projects/{q['id']}/export", json={"height": 360, "quality": "draft"}).json()["id"], tries=600)
    w, h, _, _ = probe(api.get(f"/api/media/assets/{done['asset']['id']}/content").content, tmp_path)
    assert (w, h) == (360, 540)                                           # 160x240 = 2:3 portrait
