"""The Sarness job-protocol double from the backend tests, served over HTTP for the browser tests, with the REAL OpenJutsu input schema
(copied from the engine's profile definition) and extra routes the tests use to see exactly what the engine received.

  GET  /__state    submissions (the exact inputs posted to /v1/profiles/{id}/jobs, with the name/mime/size/sha256 of every file) and every upload
  POST /__reset    forget submissions, uploads and scripted runs; restores the default control settings (clock "calls", step 1000: a job completes on its first poll)
  and the OpenJutsu Studio controls, served by tests/fake_sarness.py (see STUDIO_HARNESS.md):
  POST /__control/advance?n=1&job=   move the scripted runs forward n ticks      POST /__control/config   {clock, scenes, variant_next, ...}
  GET  /__control/runs               tick / status of every scripted run
and the Imajutsu image models (flux2-klein-4b, qwen-image-edit-2511, qwen-image-2512, z-image-turbo, qwen-image-2.1, sdxl-turbo) with their real capabilities,
native image jobs (scripted like the OpenJutsu ones, see tests/fake_image.py) and GET /__state "image_submissions" = the exact params of every image job
the engine accepted with the name/size/sha256/dimensions of every picture and the mask. See STUDIO_HARNESS.md, section "Imajutsu".
"""
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

from fastapi import Request

from tests import fake_sarness as fs

HERE = Path(__file__).parent
DEF = json.loads((HERE / "openjutsu-minimax-h3.json").read_text())

# a result file that really plays
_tmp = Path(tempfile.mkdtemp(prefix="fake-engine-"))
_out = _tmp / "result.mp4"
subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24:duration=2", "-c:v", "libx264",
                "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(_out)], check=True)
RESULT = _out.read_bytes()
fs.make_mp4 = lambda: RESULT


# A widescreen video model and the engine's SeedVR2 video upscaler, for the Quality / Aspect ratio / Enhance to 2K screens (resolution-screens.spec.ts). The files the double serves are
# small and have no relation to the sizes it announces: media_post probes the real file and brings it to the asked size, which is exactly what the specs look at.
FAKE_WIDE = {"id": "fake-wide", "name": "Fake Wide", "category": "video", "family": "fakevideo", "supported": True, "license": "Apache-2.0", "description": "Test video model with widescreen sizes.",
             "loaded": False, "vram_mb": 2000, "size": 456, "capabilities": {"modes": ["t2v", "i2v"], "negative_prompt": False, "audio": True},
             "defaults": {"steps": 8, "guidance": 1.0, "width": 1376, "height": 768, "frames": 49, "fps": 24},
             "limits": {"steps": [4, 40], "guidance": [0, 8], "frames": [25, 97], "frame_step": 24, "fps": [24, 24],
                        "resolutions": [[1376, 768], [768, 1376], [1024, 768], [768, 768]], "multiple": 32}}


def upscale_profile() -> dict:
    return {"id": "opensfield-video-upscale", "name": "Video upscale (SeedVR2)", "category": "video", "family": "seedvr2", "official": True,
            "readiness": {"state": "ready", "ready": True, "reason": None}, "residency": {"state": "unloaded"}, "memory": {"estimate_mb": 30000},
            "inputs_schema": {"video": {"type": "file", "kind": "video", "required": True, "label": "Source video"},
                              "scale": {"type": "float", "min": 1.0, "max": 4.0, "default": 2.0, "label": "Scale"},
                              "seed": {"type": "int", "min": 0, "max": 2147483647, "default": 0}},
            "capabilities": {"operations": ["upscale"]}, "notes": "SeedVR2 video upscale.", "backend": "comfyui"}


def reference_profile() -> dict:
    """The engine's second OpenJutsu profile, 'openjutsu-reference-video' (MiniMax H3 reference-to-video, up to nine pictures, no source video)."""
    e = fs.openjutsu_entry(DEF)
    e.update(id="openjutsu-reference-video", name="OpenJutsu Reference")
    e["capabilities"] = {"operations": ["reference_video"]}
    e["operation_status"] = {"reference_video": {"status": "ready", "reason": None, "feature": "openjutsu.reference-video"}}
    e["inputs_schema"] = {
        "refs": {"type": "file", "kind": "image", "multi": True, "required": True, "max_files": 64, "label": "Reference pictures", "operations": ["reference_video"]},
        "prompt": {"type": "string", "required": True, "max_length": 2000, "label": "Prompt", "operations": ["reference_video"]},
        "aspect": {"type": "enum", "values": ["16:9", "9:16", "1:1", "4:3", "3:4"], "default": "16:9", "label": "Aspect ratio", "operations": ["reference_video"]},
        "resolution": {"type": "enum", "values": ["480p", "576p", "736p", "768p"], "default": "736p", "label": "Short edge of the output", "operations": ["reference_video"]},
        "short_edge": {"type": "int", "min": 0, "max": 4096, "step": 32, "label": "Custom short edge", "operations": ["reference_video"]},
        "seconds": {"type": "float", "min": 2.0, "max": 15.0, "default": 2.5, "label": "Length in seconds", "operations": ["reference_video"]},
        "seed": {"type": "int", "min": 0, "max": 4294967295, "label": "Seed", "operations": ["reference_video"]},
        "accept_experimental": {"type": "bool", "default": False, "label": "Run although this profile has no validation record", "operations": ["reference_video"]}}
    e["limits"] = {"resolutions": {"presets": ["480p", "576p", "736p", "768p"], "max_short_edge": 768, "step": 32}, "max_source_seconds": None, "max_seconds": 15, "fps": 24,
                   "memory": {"measured": [], "estimate_mb": 86016}, "timing": {"measured": []}}
    e["reference_policy"] = {"reference_video": {"min": 1, "active_max": 9}}
    e["modes"] = [{"id": "reference_to_video", "label": "Reference to video", "operation": "reference_video", "fixed_inputs": {}, "subject_kinds": ["person", "animal", "object", "vehicle", "other"],
                   "needs": {"video": False, "refs": {"min": 1, "active_max": 9}, "subject_text": False}, "status": "ready", "reason": None, "profile": "openjutsu-reference-video"}]
    return e


def _clip(w: int, h: int, audio: bool) -> bytes:
    out = _tmp / f"clip-{w}x{h}-{int(audio)}.mp4"
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate=24:duration=2"]
    if audio:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:a", "aac", "-shortest"]
    subprocess.run([*cmd, "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)], check=True)
    return out.read_bytes()


_PNGS: dict = {}


def _png(w: int, h: int) -> bytes:
    """A real picture of the size the job asked for (the classic double returns a 4×4 stand-in)."""
    if (w, h) not in _PNGS:
        out = _tmp / f"pic-{w}x{h}.png"
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate=1", "-frames:v", "1", str(out)], check=True)
        _PNGS[(w, h)] = out.read_bytes()
    return _PNGS[(w, h)]


WIDE_RESULT = _clip(1376, 768, True)       # what 'Fake Wide' makes: its own size, with sound (like H3)
UPSCALED = _clip(2560, 1440, False)         # what the SeedVR2 profile returns: bigger, silent (like ComfyUI's output)
HOLD = {"upscale": False}
RETURNED: dict = {}      # engine job id -> sha256 of the picture file the engine returned (the engine's own copy is deleted once Semechka has fetched it)
_advance = fs._advance


def _hold_upscale(j):
    """While ``HOLD['upscale']`` is on, the SeedVR2 job stays running at 40 % (so a spec can look at the 'Enhancing resolution' stage)."""
    if HOLD["upscale"] and j["status"] not in ("completed", "failed", "cancelled") and any(
            x["job"] == j["id"] and x["profile"] == "opensfield-video-upscale" for x in fs.STATE["profile_submissions"]):
        j.update(status="running", progress=0.4, progress_text="Upscaling, step 4 of 10")
        return
    before = j["status"]
    _advance(j)
    sm = j.get("simple") or {}
    if before != "completed" and j["status"] == "completed" and j["kind"] == "image" and sm.get("width") and sm.get("height") and j["id"] not in fs.STATE["runs"]:
        fs.STATE["files"][f"f_{j['id']}"] = _png(int(sm["width"]), int(sm["height"]))
        RETURNED[j["id"]] = hashlib.sha256(fs.STATE["files"][f"f_{j['id']}"]).hexdigest()
    if before != "completed" and j["status"] == "completed" and j["kind"] == "video":
        fid = f"f_{j['id']}"
        if any(x["job"] == j["id"] and x["profile"] == "opensfield-video-upscale" for x in fs.STATE["profile_submissions"]):
            fs.STATE["files"][fid] = UPSCALED
        elif (j.get("simple") or {}).get("model") == "fake-wide":
            fs.STATE["files"][fid] = WIDE_RESULT


fs._advance = _hold_upscale


def add_models():
    if not any(m["id"] == "fake-wide" for m in fs.MODELS):
        clip = next(m for m in fs.MODELS if m["id"] == "fake-clip")
        # 'Fake Narrow' keeps the classic double's own two small sizes: none of the four shapes (the model that cannot be asked for anything). 'Fake Clip' gains widescreen sizes so the older
        # specs, which press Generate with the default 1080p 16:9, still make a video; it still cannot make 4:3 or 1:1.
        narrow = json.loads(json.dumps(clip))
        narrow.update(id="fake-narrow", name="Fake Narrow")
        clip["limits"]["resolutions"] = [*clip["limits"]["resolutions"], [1280, 720], [720, 1280]]
        # 'Fake Ref' is a video model with MiniMax H3's reference-to-video: first-frame i2v takes one picture, r2v takes up to nine (the 0.13.2 engine contract)
        ref = json.loads(json.dumps(clip))
        ref.update(id="fake-ref", name="Fake Ref")
        ref["capabilities"] = {**ref["capabilities"], "modes": ["t2v", "i2v", "r2v"], "references": 9}
        fs.MODELS.extend([FAKE_WIDE, narrow, ref])


def setup():
    fs.reset()
    fs.use_imajutsu()
    add_models()
    fs.STATE["profiles"] = [fs.openjutsu_entry(DEF), upscale_profile(), reference_profile()]
    HOLD["upscale"] = False
    defaults()


def defaults():
    """Compatible with the older specs: a job runs its whole script on the first status poll (so it simply completes). A Studio test that wants to look at
    the states POSTs /__control/config {"clock": "manual"} and steps with /__control/advance."""
    fs.STATE.update(clock="calls", step=1000)


setup()


@fs.app.get("/__state")
def state():
    return {"submissions": fs.STATE["profile_submissions"],
            "uploads": {k: {"size": len(v), "sha256": hashlib.sha256(v).hexdigest(), "name": (fs.STATE["upload_meta"].get(k) or {}).get("name"),
                            "mime": (fs.STATE["upload_meta"].get(k) or {}).get("mime")} for k, v in fs.STATE["uploads"].items()},
            "control": {k: fs.STATE[k] for k in fs._CTRL_KEYS}, "estimates": fs.STATE["estimates"],
            # the plain (not scripted) picture jobs: exactly what the engine was asked for, and the hash of the file it returned (the picture pipeline stores that file as it is)
            "plain_images": [{"job": jid, "status": j["status"], "simple": j.get("simple") or {}, "file_sha256": RETURNED.get(jid)}
                             for jid, j in fs.STATE["jobs"].items() if j.get("kind") == "image" and jid not in fs.STATE["runs"]],
            "image_submissions": fs.STATE["image_submissions"], "model_estimates": fs.STATE["model_estimates"], "video_submissions": [x for x in fs.STATE["submissions"] if x.get("kind") == "video"]}


@fs.app.post("/__reset")
def reset():
    profiles = fs.STATE["profiles"]
    fs.reset()
    fs.use_imajutsu()
    fs.STATE["profiles"] = profiles
    HOLD["upscale"] = False
    RETURNED.clear()
    defaults()
    return {"ok": True}


@fs.app.post("/__control/chat_reply")
async def chat_reply(request: Request):
    """Queue the next chat reply: {"reasoning": ["line one\\n", ...], "content": "answer", "delay": 0.05}. A model that exposes its reasoning stream sends
    those chunks as reasoning deltas first; leave `reasoning` out for a model without one. `delay` is the pause after every chunk."""
    fs.STATE["chat_script"].append(await request.json())
    return {"queued": len(fs.STATE["chat_script"])}


@fs.app.post("/__control/hold_upscale")
def hold_upscale(on: int = 1):
    HOLD["upscale"] = bool(on)
    return {"hold": HOLD["upscale"]}


app = fs.app
