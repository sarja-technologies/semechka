"""Phase 3 AI-Native Video Studio backend tests:
- Audio file uploads (WAV/MP3) sniffed & probed as kind='audio'
- Real FFmpeg multitrack composition export (image clips + video clips + xfade transitions + V2 overlay + animated drawtext + multitrack audio with fades)
- Project-scoped media aggregation (AI-generated MediaJobs via project_id + imported media_ids)
- Curated fonts endpoint and full v2 project persistence."""
from __future__ import annotations

import shutil
import subprocess
import time

import pytest

from . import fake_sarness as fs
from .imajutsu_helpers import boot_images
from .test_media_library import ff, probe, up, wait_edit

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg not installed")


@pytest.fixture
def api(app, st, sarness_url):
    a = boot_images(app, st, sarness_url)
    with a.c:
        yield a


@pytest.fixture(scope="module")
def media_samples(tmp_path_factory):
    d = tmp_path_factory.mktemp("studio")
    vid1 = ff(
        "-f", "lavfi", "-i", "color=c=#1b3a57:size=320x180:rate=24:duration=3",
        "-f", "lavfi", "-i", "sine=frequency=330:duration=3",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
        out=d / "vid1.mp4",
    )
    vid2 = ff(
        "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24:duration=2.5",
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        out=d / "vid2.mp4",
    )
    img1 = ff(
        "-f", "lavfi", "-i", "color=c=#c84b31:size=640x360:duration=1",
        "-frames:v", "1",
        out=d / "img1.png",
    )
    img2 = ff(
        "-f", "lavfi", "-i", "color=c=#2ec4b6:size=320x320:duration=1",
        "-frames:v", "1",
        out=d / "overlay.png",
    )
    wav = ff(
        "-f", "lavfi", "-i", "sine=frequency=523.25:duration=4",
        "-c:a", "pcm_s16le",
        out=d / "music.wav",
    )
    mp3 = ff(
        "-f", "lavfi", "-i", "sine=frequency=659.25:duration=2.5",
        "-c:a", "libmp3lame", "-b:a", "128k",
        out=d / "bed.mp3",
    )
    return {"vid1": vid1, "vid2": vid2, "img1": img1, "img2": img2, "wav": wav, "mp3": mp3}


def test_audio_upload_wav_and_mp3(api, media_samples):
    r_wav = up(api, media_samples["wav"], "music.wav")
    assert r_wav.status_code == 200, r_wav.text
    aw = r_wav.json()
    assert aw["kind"] == "audio"
    assert aw["mime"] == "audio/wav"
    assert abs((aw["duration"] or 0) - 4.0) < 0.25

    r_mp3 = up(api, media_samples["mp3"], "bed.mp3")
    assert r_mp3.status_code == 200, r_mp3.text
    am = r_mp3.json()
    assert am["kind"] == "audio"
    assert am["mime"] == "audio/mpeg"
    assert abs((am["duration"] or 0) - 2.5) < 0.35

    # Audio content is streamable from the Library endpoint
    dl = api.get(f"/api/media/assets/{aw['id']}/content")
    assert dl.status_code == 200
    assert dl.headers["content-type"].startswith("audio/wav")
    assert len(dl.content) > 1000


def test_editor_fonts_and_v2_project_persistence(api, media_samples):
    fonts_r = api.get("/api/editor/fonts")
    assert fonts_r.status_code == 200
    fonts = fonts_r.json()["fonts"]
    assert len(fonts) >= 4
    assert {f["id"] for f in fonts} >= {"sans", "serif", "mono", "condensed", "display"}

    img = up(api, media_samples["img1"], "img1.png").json()
    wav = up(api, media_samples["wav"], "music.wav").json()
    doc = {
        "v": 2,
        "canvas": {"aspect": "16:9", "fit": "contain", "fps": 24, "bg": "#101014"},
        "volume": 1.1,
        "media_ids": [img["id"], wav["id"]],
        "export_preset": {"height": 720, "format": "mp4", "quality": "standard", "fps": 24, "enhance_2k": False},
        "clips": [
            {
                "id": "c1",
                "asset": img["id"],
                "kind": "image",
                "track": 0,
                "start": 0,
                "end": 3.0,
                "scale": 1.15,
                "x": 0.05,
                "y": -0.05,
                "label": "Hero Still",
                "prompt": "red studio backdrop",
                "model": "FLUX.2 Klein",
            }
        ],
        "texts": [
            {
                "id": "t1",
                "text": "Opening Title",
                "start": 0.2,
                "end": 2.6,
                "font": "serif",
                "size": 56,
                "weight": "bold",
                "color": "#ffffff",
                "bg": "#000000",
                "x": 0.5,
                "y": 0.8,
                "align": "center",
                "anim_in": "slide_up",
                "anim_out": "fade",
                "anim_dur": 0.4,
            }
        ],
        "audio_clips": [
            {
                "id": "a1",
                "asset": wav["id"],
                "label": "Music Bed",
                "track": 0,
                "at": 0.25,
                "start": 0.0,
                "end": 2.5,
                "volume": 0.75,
                "mute": False,
                "fade_in": 0.3,
                "fade_out": 0.4,
            }
        ],
    }
    p = api.post("/api/editor/projects", json={"title": "Studio v2", "doc": doc}).json()
    assert p["clips"] == 1 and p["texts"] == 1 and p["audio_clips"] == 1
    assert abs(p["duration"] - 3.0) < 0.01

    reopened = api.get(f"/api/editor/projects/{p['id']}").json()
    assert reopened["doc"]["clips"][0]["kind"] == "image"
    assert reopened["doc"]["clips"][0]["prompt"] == "red studio backdrop"
    assert reopened["doc"]["texts"][0]["text"] == "Opening Title"
    assert reopened["doc"]["audio_clips"][0]["fade_in"] == 0.3
    assert reopened["doc"]["export_preset"]["height"] == 720
    assert reopened["doc"]["media_ids"] == [img["id"], wav["id"]]


def test_project_media_aggregates_generated_jobs_and_imports(api, media_samples):
    fs.STATE["worker_alive"] = True
    p = api.post("/api/editor/projects", json={"title": "AI Project"}).json()
    pid = p["id"]

    # Generate an AI image scoped to this Video Studio project via Phase 2 queue
    img_model = next(
        m for m in api.get("/api/media/options", params={"kind": "image"}).json()["models"]
        if "klein" in (m["alias"] + m["id"]).lower()
    )
    job_r = api.post(
        "/api/media/jobs",
        json={
            "kind": "image",
            "model_id": img_model["id"],
            "prompt": "cinematic neon alley in rain",
            "width": 512,
            "height": 512,
            "steps": 4,
            "project_id": pid,
            "origin": "studio",
            "enqueue": True,
        },
    )
    assert job_r.status_code == 200, job_r.text
    jid = job_r.json()["id"]

    # Step fake_sarness manual clock until the queued image job completes
    for _ in range(10):
        fs.advance(5)
        q = api.get("/api/media/queue", params={"project_id": pid}).json()
        if any(j["id"] == jid and j["status"] == "completed" for j in q["finished"]):
            break
    else:
        pytest.fail(f"Project-scoped image job did not complete: {q}")

    # Also upload an audio file and pin it in media_ids
    wav = up(api, media_samples["wav"], "score.wav").json()
    saved = api.put(
        f"/api/editor/projects/{pid}",
        json={"title": "AI Project", "doc": {**p["doc"], "media_ids": [wav["id"]]}, "version": p["version"]},
    )
    assert saved.status_code == 200

    pm = api.get(f"/api/editor/projects/{pid}/media")
    assert pm.status_code == 200, pm.text
    body = pm.json()
    assert len(body["generated"]) == 1
    assert body["generated"][0]["job_id"] == jid
    assert body["generated"][0]["prompt"] == "cinematic neon alley in rain"
    assert body["generated"][0]["kind"] == "image"
    assert len(body["generated"][0]["variants"]) >= 1
    assert len(body["imported"]) == 1
    assert body["imported"][0]["id"] == wav["id"]
    assert body["imported"][0]["kind"] == "audio"


def test_multitrack_ffmpeg_export_image_video_transitions_overlay_text_audio(api, media_samples, tmp_path):
    v1 = up(api, media_samples["vid1"], "vid1.mp4").json()
    v2 = up(api, media_samples["vid2"], "vid2.mp4").json()
    im1 = up(api, media_samples["img1"], "img1.png").json()
    im2 = up(api, media_samples["img2"], "overlay.png").json()
    wav = up(api, media_samples["wav"], "music.wav").json()

    # Main track: img1 (2.5s) -> crossfade 0.5s -> vid1 (2.0s) -> wipeleft 0.5s -> vid2 (2.0s)
    # Expected total duration = 2.5 + 2.0 + 2.0 - 0.5 - 0.5 = 5.5s
    doc = {
        "v": 2,
        "canvas": {"aspect": "16:9", "fit": "contain", "fps": 24, "bg": "#000000"},
        "volume": 1.0,
        "clips": [
            {
                "id": "c_img",
                "asset": im1["id"],
                "kind": "image",
                "track": 0,
                "start": 0.0,
                "end": 2.5,
                "scale": 1.1,
                "x": 0.0,
                "y": 0.0,
                "label": "Still Intro",
            },
            {
                "id": "c_v1",
                "asset": v1["id"],
                "kind": "video",
                "track": 0,
                "start": 0.3,
                "end": 2.3,
                "volume": 0.6,
                "transition": {"type": "crossfade", "duration": 0.5},
                "label": "Scene One",
            },
            {
                "id": "c_v2",
                "asset": v2["id"],
                "kind": "video",
                "track": 0,
                "start": 0.0,
                "end": 2.0,
                "transition": {"type": "wipeleft", "duration": 0.5},
                "label": "Scene Two",
            },
            {
                "id": "c_ov",
                "asset": im2["id"],
                "kind": "image",
                "track": 1,
                "at": 0.8,
                "start": 0.0,
                "end": 2.2,
                "scale": 0.35,
                "x": 0.25,
                "y": -0.2,
                "opacity": 0.85,
                "label": "Corner Badge",
            },
        ],
        "texts": [
            {
                "id": "tx1",
                "text": "Semechka Video Studio",
                "start": 0.2,
                "end": 4.2,
                "font": "sans",
                "size": 48,
                "weight": "bold",
                "color": "#ffdd00",
                "bg": "#111111",
                "x": 0.5,
                "y": 0.82,
                "align": "center",
                "anim_in": "slide_up",
                "anim_out": "fade",
                "anim_dur": 0.35,
            }
        ],
        "audio_clips": [
            {
                "id": "au1",
                "asset": wav["id"],
                "label": "Score",
                "track": 0,
                "at": 0.4,
                "start": 0.1,
                "end": 3.5,
                "volume": 0.85,
                "mute": False,
                "fade_in": 0.35,
                "fade_out": 0.45,
            }
        ],
    }

    p = api.post("/api/editor/projects", json={"title": "Full Multitrack", "doc": doc}).json()
    assert abs(p["duration"] - 5.5) < 0.02

    exp = api.post(f"/api/editor/projects/{p['id']}/export", json={"height": 360, "format": "mp4", "quality": "draft", "fps": 24})
    assert exp.status_code == 200, exp.text
    done = wait_edit(api, exp.json()["id"], tries=600)
    assert done["status"] == "completed", done
    asset = done["asset"]
    assert asset["kind"] == "video" and asset["mime"] == "video/mp4"

    raw = api.get(f"/api/media/assets/{asset['id']}/content").content
    w, h, dur, has_audio = probe(raw, tmp_path)
    assert (w, h) == (640, 360)
    assert has_audio is True
    assert abs(dur - 5.5) < 0.35

    # Extract two distinct frames (t=0.5s during image+text vs t=4.8s during testsrc2) and confirm they differ
    mp4_path = tmp_path / "rendered.mp4"
    mp4_path.write_bytes(raw)
    f1 = tmp_path / "f1.ppm"
    f2 = tmp_path / "f2.ppm"
    subprocess.run(["ffmpeg", "-y", "-ss", "0.5", "-i", str(mp4_path), "-frames:v", "1", str(f1)], check=True, capture_output=True)
    subprocess.run(["ffmpeg", "-y", "-ss", "4.8", "-i", str(mp4_path), "-frames:v", "1", str(f2)], check=True, capture_output=True)
    assert f1.read_bytes() != f2.read_bytes()


def test_silent_ai_video_with_missing_media_audio_metadata_exports_cleanly(media_samples, tmp_path):
    """Regression: AI-generated videos (e.g. Wan 2.2) stored by media_svc have empty `media: {}` metadata.
    `resolve_audio_flags` must factually probe the file so silent videos never emit `[i:a:0]`."""
    from types import SimpleNamespace
    from semechka import editor_render as er
    from semechka import media_lib

    p_img = tmp_path / "still.png"
    p_vid = tmp_path / "silent_ai.mp4"
    p_wav = tmp_path / "bed.wav"
    p_img.write_bytes(media_samples["img1"])
    p_vid.write_bytes(media_samples["vid2"])
    p_wav.write_bytes(media_samples["wav"])

    doc = {
        "v": 2,
        "canvas": {"aspect": "16:9", "fit": "contain", "fps": 24, "bg": "#000000"},
        "volume": 1.0,
        "clips": [
            {"id": "c1", "asset": "ma_img", "kind": "image", "track": 0, "start": 0, "end": 2.0},
            {"id": "c2", "asset": "ma_vid", "kind": "video", "track": 0, "start": 0, "end": 1.5, "transition": {"type": "crossfade", "duration": 0.4}},
        ],
        "texts": [
            {"id": "t1", "text": "Silent AI Clip", "start": 0.2, "end": 2.5, "font": "serif", "size": 48, "weight": "bold",
             "color": "#ffffff", "bg": "#000000", "x": 0.5, "y": 0.8, "align": "center", "anim_in": "slide_up", "anim_out": "fade", "anim_dur": 0.3}
        ],
        "audio_clips": [
            {"id": "a1", "asset": "ma_wav", "label": "Bed", "track": 0, "at": 0.2, "start": 0, "end": 2.5, "volume": 0.8, "mute": False, "fade_in": 0.3, "fade_out": 0.3}
        ],
    }
    infos = {
        "ma_img": {"kind": "image", "mime": "image/png", "width": 640, "height": 360, "duration": None, "media": {}},
        "ma_vid": {"kind": "video", "mime": "video/mp4", "width": 320, "height": 180, "duration": 2.5, "media": {}},
        "ma_wav": {"kind": "audio", "mime": "audio/wav", "width": None, "height": None, "duration": 4.0, "media": {"audio": True}},
    }
    req = SimpleNamespace(height=360, format="mp4", quality="draft", fps=24)
    plan = er.plan_timeline(doc, infos, req)
    out = tmp_path / "ai_out.mp4"
    cmd = er.build_command(media_lib.ffbin("ffmpeg"), plan, {"ma_img": p_img, "ma_vid": p_vid, "ma_wav": p_wav}, req, out, tmp_dir=tmp_path)
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr[-800:]
    w, h, dur, has_audio = probe(out.read_bytes(), tmp_path)
    assert (w, h) == (640, 360) and has_audio is True and abs(dur - 3.1) < 0.35


def test_v1_opacity_and_short_clip_transition_clamp_parity(media_samples, tmp_path):
    """V1 opacity < 1 composites over canvas bg in FFmpeg, and transition overlaps clamp to 0.45 * min(prev, cur)."""
    from types import SimpleNamespace
    from semechka import editor_render as er
    from semechka import media_lib

    p_img = tmp_path / "op_still.png"
    p_vid = tmp_path / "op_vid.mp4"
    p_img.write_bytes(media_samples["img1"])
    p_vid.write_bytes(media_samples["vid2"])

    doc = {
        "v": 2,
        "canvas": {"aspect": "16:9", "fit": "contain", "fps": 24, "bg": "#112233"},
        "volume": 1.0,
        "clips": [
            {"id": "c1", "asset": "ma_img", "kind": "image", "track": 0, "start": 0, "end": 2.5, "opacity": 0.5},
            {"id": "c2", "asset": "ma_vid", "kind": "video", "track": 0, "start": 0, "end": 0.8, "transition": {"type": "fadeblack", "duration": 0.5}},
            {"id": "c3", "asset": "ma_vid", "kind": "video", "track": 0, "start": 0, "end": 1.0, "transition": {"type": "wiperight", "duration": 0.5}},
        ],
    }
    infos = {
        "ma_img": {"kind": "image", "mime": "image/png", "width": 640, "height": 360, "duration": None, "media": {}},
        "ma_vid": {"kind": "video", "mime": "video/mp4", "width": 320, "height": 180, "duration": 2.5, "media": {"audio": False}},
    }
    req = SimpleNamespace(height=360, format="mp4", quality="draft", fps=24)
    plan = er.plan_timeline(doc, infos, req)
    assert plan["clips"][1]["tr_dur"] == 0.36
    assert plan["clips"][2]["tr_dur"] == 0.36
    assert abs(plan["total"] - 3.58) < 0.01

    out = tmp_path / "op_out.mp4"
    cmd = er.build_command(media_lib.ffbin("ffmpeg"), plan, {"ma_img": p_img, "ma_vid": p_vid}, req, out, tmp_dir=tmp_path)
    assert any("colorchannelmixer=aa=0.500" in x for x in cmd)
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr[-800:]
    w, h, dur, _ = probe(out.read_bytes(), tmp_path)
    assert (w, h) == (640, 360) and abs(dur - 3.58) < 0.3


@pytest.mark.asyncio
async def test_chunked_2k_export_splits_and_blends_overlapping_long_timelines(st, media_samples, tmp_path, monkeypatch):
    """Long timelines (> 2.5s) are split into overlapping <= 2.65s segments (2.0s core + 0.5s overlap) for SeedVR2
    2K enhancement and cross-dissolved across the shared 0.5s window while preserving exact total duration."""
    from semechka import media_lib, media_post
    from semechka.models import Backend
    from semechka.routers import editor as ed_router

    windows = ed_router._plan_2k_segments(10.5, core_s=2.0, overlap_s=0.5)
    assert len(windows) == 5
    # Verify every segment is <= 2.65s and each segment after the 1st overlaps the previous one by exactly 0.5s
    for idx, (st_s, dur_s) in enumerate(windows):
        assert dur_s <= 2.65
        if idx > 0:
            prev_end = windows[idx - 1][0] + windows[idx - 1][1]
            assert abs((prev_end - st_s) - 0.5) < 1e-6

    src = tmp_path / "long_base.mp4"
    src.write_bytes(
        ff(
            "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=6.5",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=6.5",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            out=src,
        )
    )
    uploaded_segments: list[str] = []
    submitted_inputs: list[dict] = []

    class FakeUpscaleAdapter:
        async def media_upload(self, fh, mime, name):
            data = fh.read()
            p = tmp_path / f"up_{len(uploaded_segments)}.mp4"
            p.write_bytes(data)
            uploaded_segments.append(str(p))
            return p.name

        async def media_submit_profile(self, profile, inputs, key):
            submitted_inputs.append(dict(inputs))
            return f"rem_{len(submitted_inputs) - 1}"

        async def media_status(self, remote_id):
            idx = int(remote_id.split("_")[1])
            return {"status": "completed", "progress": 1.0, "outputs": [{"ref": uploaded_segments[idx], "discard_id": remote_id}]}

        async def media_fetch_to(self, ref, dest, cap):
            # Simulate SeedVR2 2x upscale of the segment
            ff("-i", ref, "-vf", "scale=1280:720", "-c:v", "libx264", "-pix_fmt", "yuv420p", out=dest)

        async def media_discard(self, *a, **kw):
            pass

    with st.db.session(write=True) as s:
        b = Backend(id="b_2k_test", name="Spark2K", adapter="sarness", base_url="http://127.0.0.1:9", enabled=True)
        s.add(b)
    monkeypatch.setattr(media_post, "video_upscaler", lambda _st, _s, _bid: {"profile": media_post.VIDEO_PROFILE, "scale": True, "max_scale": 4.0, "chunking": True})
    monkeypatch.setattr("semechka.media_svc.adapter_for", lambda _b, _st: FakeUpscaleAdapter())

    t = media_lib.EditTask(id="ex_chunk2k", user_id="u1", source="ep_1", kind="video", mode="reencode")
    merged = await ed_router._enhance_export_2k(st, t, "b_2k_test", src, tmp_path, 2.0, 6.5, media_lib.ffbin("ffmpeg"), fps=24)
    assert len(submitted_inputs) == 3  # 6.5s split into [0.0..2.5], [2.0..4.5], [4.0..6.5]
    assert all(inp.get("chunking") == "on" and inp.get("scale") == 2.0 for inp in submitted_inputs)
    w, h, dur, _ = probe(merged.read_bytes(), tmp_path)
    assert (w, h) == (1280, 720) and abs(dur - 6.5) < 0.2


def test_real_decoded_audio_waveform_endpoint_distinguishes_silence_and_tone(api, tmp_path):
    """GET /api/editor/waveform/{aid} decodes actual PCM samples via FFmpeg and returns non-zero peaks for active regions and 0 for silence."""
    # Synthesize a 4.0s WAV that is silent for [0..2.0s] and has a 440Hz tone for [2.0..4.0s]
    half_tone = ff(
        "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono:d=2.0",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=2.0",
        "-filter_complex", "[0:a][1:a]concat=n=2:v=0:a=1[aout]",
        "-map", "[aout]", "-c:a", "pcm_s16le",
        out=tmp_path / "half_tone.wav",
    )
    asset = up(api, half_tone, "half_tone.wav").json()
    wf_r = api.get(f"/api/editor/waveform/{asset['id']}", params={"bins": 80})
    assert wf_r.status_code == 200, wf_r.text
    wf = wf_r.json()
    assert wf["id"] == asset["id"]
    assert abs(wf["duration"] - 4.0) < 0.25
    peaks = wf["peaks"]
    assert len(peaks) == 80
    first_half = peaks[:35]
    second_half = peaks[45:]
    assert max(first_half) < 0.05
    assert min(second_half) > 0.65




