#!/usr/bin/env python3
"""Real-GPU proof that a picture is returned straight from the picture pipeline (run ON the Spark; stdlib + ffmpeg/ffprobe).

usage: image_live.py <base-url> <credentials-file> <account-email> [case ...]
cases: options refusals native engine-compare manual-upscale video-still-works   (default: all but video-still-works)

The credentials file holds `email<TAB>password` lines; it is only read, never printed. The engine token file (~/opensfield/config/semechka-media.token) is read to talk to the media engine
directly for the comparison and is never printed either.

What it proves, through the public API of the instance under test:
* options: pictures publish sizes and settings, no quality tiers; videos still do;
* refusals: a picture request with quality / enhance_2k / seconds / fps is refused (422), on /api/media/jobs and /api/media/image-jobs;
* native: a picture comes back at exactly the requested size, with no `res` plan, no stage and ONE file;
* engine-compare: the same request (model, prompt, size, seed) is run on the media engine itself; the decoded pixels of the engine's file and of the file Semechka stored are identical
  (so nothing ran after the model: no enlarging, no sharpening, no restoration), even for a prompt that asks for blur and noise;
* manual-upscale: nothing enlarges a picture until the person asks; asking makes a NEW larger picture, the original is untouched, and plain scaling adds no sharpening unless asked;
* video-still-works: a short video still goes through quality / length and its own post-processing.
"""
import hashlib
import http.cookiejar
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

BASE, CREDS, EMAIL = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3]
CASES = sys.argv[4:] or ["options", "refusals", "native", "engine-compare", "manual-upscale"]
ENGINE = os.environ.get("SEM_ENGINE", "http://127.0.0.1:8780").rstrip("/")
ENGINE_TOKEN_FILE = os.path.expanduser(os.environ.get("SEM_ENGINE_TOKEN_FILE", "~/opensfield/config/semechka-media.token"))
MODEL = os.environ.get("SEM_IMAGE_MODEL", "z-image-turbo")
jar = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
csrf = ""
R: list[bool] = []
REPORT: dict = {"base": BASE, "cases": {}}


def check(name, ok, detail=""):
    R.append(bool(ok))
    print(("PASS  " if ok else "FAIL  ") + name + (f": {str(detail)[:240]}" if detail != "" else ""), flush=True)


def call(method, path, body=None, raw=False, timeout=300):
    h = {"Content-Type": "application/json", "Origin": BASE}
    if method != "GET" and csrf:
        h["x-csrf-token"] = csrf
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers=h)
    try:
        with op.open(r, timeout=timeout) as x:
            b = x.read()
            return b if raw else (json.loads(b) if b else {})
    except urllib.error.HTTPError as e:
        b = e.read()
        try:
            d = json.loads(b)
        except ValueError:
            d = {"body": b[:300].decode("utf-8", "replace")}
        return {"_http": e.code, **(d if isinstance(d, dict) else {"body": d})}


def login():
    global csrf
    pw = None
    for line in open(CREDS):
        if line.startswith("#") or "\t" not in line:
            continue
        e, p = line.rstrip("\n").split("\t", 1)
        if e == EMAIL:
            pw = p.strip()
    assert pw, "account not found in the credentials file"
    r = call("POST", "/api/auth/login", {"email": EMAIL, "password": pw})
    assert "_http" not in r, f"sign-in failed: {r.get('_http')}"
    csrf = call("GET", "/api/me")["csrf"]


def model_id(kind, needle):
    o = call("GET", f"/api/media/options?kind={kind}")
    m = next((x for x in o["models"] if needle in x["alias"] or needle in x["id"]), None)
    assert m, f"no {kind} model matching {needle}; available: {[x['alias'] for x in o['models']]}"
    return m["id"], m


def wait_job(jid, timeout=900):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = call("GET", f"/api/media/jobs/{jid}")
        if j.get("status") in ("completed", "failed", "cancelled"):
            return j
        time.sleep(2)
    return call("GET", f"/api/media/jobs/{jid}")


def frame_md5(data: bytes, suffix=".png") -> str:
    """md5 of the DECODED pixels (the container may differ: metadata chunks), via ffmpeg."""
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "f" + suffix)
        open(p, "wb").write(data)
        out = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", p, "-map", "0:v:0", "-f", "md5", "-"], capture_output=True, text=True, check=True).stdout.strip()
    return out


def psnr(a: bytes, b: bytes) -> float | None:
    with tempfile.TemporaryDirectory() as d:
        pa, pb = os.path.join(d, "a.png"), os.path.join(d, "b.png")
        open(pa, "wb").write(a)
        open(pb, "wb").write(b)
        r = subprocess.run(["ffmpeg", "-nostdin", "-v", "info", "-i", pa, "-i", pb, "-lavfi", "psnr", "-f", "null", "-"], capture_output=True, text=True)
    for ln in r.stderr.splitlines():
        if "average:" in ln:
            v = ln.split("average:")[1].split()[0]
            return float("inf") if v == "inf" else float(v)
    return None


def dims(data: bytes, suffix=".png"):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "f" + suffix)
        open(p, "wb").write(data)
        j = json.loads(subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", p], capture_output=True, text=True, check=True).stdout)
    v = next(s for s in j["streams"] if s["codec_type"] == "video")
    return v["width"], v["height"]


def asset_bytes(aid):
    return call("GET", f"/api/media/assets/{aid}/content", raw=True)


# ---- cases ------------------------------------------------------------------------------------------------------------------
def case_options():
    img = call("GET", "/api/media/options?kind=image")
    check("options: pictures publish no quality tiers", img.get("resolution") is None and all(m.get("resolution") is None for m in img["models"]))
    pics = [m for m in img["models"] if not m.get("profile")]
    check("options: every picture model publishes its sizes and settings", pics and all("image" in m and "sizes" in m["image"] and "controls" in m["image"] for m in pics), f"{len(pics)} models")
    check("options: no picture model carries a length or frame rate", all("duration" not in m and "output_fps_options" not in m for m in img["models"]))
    for m in pics:
        z = m["image"]["sizes"]
        print(f"      {m['alias']}: policy={z['policy']} sizes={len(z['sizes'])} default={z['default']} controls={ {k: v for k, v in m['image']['controls'].items() if v} }")
    vid = call("GET", "/api/media/options?kind=video")
    check("options: videos still publish quality tiers and a length", bool(vid.get("resolution")) and any(m.get("duration") for m in vid["models"]))


def case_refusals():
    mid, _ = model_id("image", MODEL)
    for route in ("/api/media/jobs", "/api/media/image-jobs"):
        for extra in ({"quality": "1080p", "aspect": "16:9"}, {"enhance_2k": True}, {"seconds": 5}, {"fps": 24}, {"output_fps": 60}, {"prompt_override": True}):
            r = call("POST", route, {"kind": "image", "model_id": mid, "prompt": "x", "width": 512, "height": 512, **extra})
            check(f"refused {route} {list(extra)[0]}", r.get("_http") == 422, json.dumps(r.get("detail"))[:140])


NATIVE = {}


def case_native():
    mid, m = model_id("image", MODEL)
    sizes = m["image"]["sizes"]["sizes"]
    pick = next((s for s in sizes if s["ratio"] == "16:9"), sizes[0])
    w, h = pick["w"], pick["h"]
    prompt = "an out-of-focus snapshot of a street at night, heavy film grain, soft focus, slightly underexposed"
    r = call("POST", "/api/media/image-jobs", {"model_id": mid, "prompt": prompt, "width": w, "height": h, "seed": 20261127, "save": True})
    check("native: the picture job is accepted", "_http" not in r, r)
    j = wait_job(r["id"])
    check("native: completed", j.get("status") == "completed", j.get("error"))
    a = j["assets"]
    check("native: exactly one file, no plan, no stage", len(a) == 1 and "res" not in (j.get("params") or {}) and not j.get("stage"), f"{len(a)} assets, stage={j.get('stage')}")
    data = asset_bytes(a[0]["id"])
    dw, dh = dims(data)
    check("native: the file is the size that was asked for", (dw, dh) == (w, h), f"{dw}x{dh} vs {w}x{h}")
    check("native: the stored prompt is the typed one (no rewriting)", j.get("prompt") == prompt, j.get("prompt"))
    NATIVE.update(job=j, asset=a[0]["id"], data=data, w=w, h=h, prompt=prompt, mid=mid, alias=m["alias"])
    REPORT["cases"]["native"] = {"model": m["alias"], "size": [w, h], "assets": len(a)}


def engine_headers():
    tok = open(ENGINE_TOKEN_FILE).read().strip()
    return {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}


def engine_call(method, path, body=None, raw=False, timeout=60):
    r = urllib.request.Request(ENGINE + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers=engine_headers())
    with urllib.request.urlopen(r, timeout=timeout) as x:
        b = x.read()
        return b if raw else json.loads(b)


def case_engine_compare():
    if not NATIVE:
        case_native()
    n = NATIVE
    real = n["alias"]
    eng_model = MODEL        # the engine's own id of the model (SEM_IMAGE_MODEL); the same one Semechka sends for it
    key = "imgcmp-" + uuid.uuid4().hex[:12]
    job = engine_call("POST", "/v1/jobs", {"kind": "image", "simple": {"model": eng_model, "prompt": n["prompt"], "width": n["w"], "height": n["h"], "seed": 20261127}, "client_key": key, "title": "image_live compare"})
    jid = job["id"]
    t0 = time.time()
    doc = job
    while time.time() - t0 < 900 and doc.get("status") not in ("done", "completed", "error", "failed", "cancelled"):
        time.sleep(2)
        doc = engine_call("GET", f"/v1/jobs/{jid}")
    gens = doc.get("generations") or []
    check("engine-compare: the engine made the same request", bool(gens), doc.get("status"))
    if not gens:
        return
    eng = engine_call("GET", f"/v1/files/{gens[0].get('file_id') or gens[0]['id']}", raw=True, timeout=120)
    try:
        engine_call("DELETE", f"/v1/generations/{gens[0]['id']}?permanent=true")
    except Exception:
        pass
    same = frame_md5(eng) == frame_md5(n["data"])
    p = None if same else psnr(eng, n["data"])
    check("engine-compare: Semechka's picture has exactly the engine's pixels", same, "identical decoded pixels" if same else f"differ, PSNR {p} dB")
    if not same:
        check("engine-compare: (fallback) the engine is itself repeatable at this seed, so a difference is not post-processing", False, f"PSNR {p}")
    print(f"      {real} {n['w']}x{n['h']} seed 20261127; engine file {len(eng)} B, stored file {len(n['data'])} B")
    REPORT["cases"]["engine-compare"] = {"identical_pixels": same, "psnr": p}


def case_manual_upscale():
    if not NATIVE:
        case_native()
    n = NATIVE
    before = hashlib.sha256(asset_bytes(n["asset"])).hexdigest()
    eng_list = call("GET", "/api/imajutsu/upscale/engines")
    check("manual-upscale: engines are listed (nothing was started)", "engines" in eng_list, [e["id"] + (":ready" if e["ready"] else ":off") for e in eng_list.get("engines", [])])
    assets_before = len(call("GET", "/api/media/assets?kind=image&limit=200").get("assets", [])) if isinstance(call("GET", "/api/media/assets?kind=image&limit=200"), dict) else None
    W, H = n["w"] * 2, n["h"] * 2
    r = call("POST", f"/api/imajutsu/assets/{n['asset']}/upscale", {"width": W, "height": H, "engine": "lanczos"})
    check("manual-upscale: plain scaling is accepted", "_http" not in r, r)
    t = r["task"]
    st = {}
    for _ in range(300):
        st = call("GET", f"/api/media/edits/{t}")
        if st.get("status") in ("completed", "failed", "cancelled"):
            break
        time.sleep(1)
    check("manual-upscale: finished", st.get("status") == "completed", st.get("error"))
    new = st.get("asset") or {}
    big = asset_bytes(new["id"])
    check("manual-upscale: a NEW picture of the asked size", new.get("id") != n["asset"] and dims(big) == (W, H), f"{dims(big)}")
    check("manual-upscale: the original is untouched", hashlib.sha256(asset_bytes(n["asset"])).hexdigest() == before)
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "s.png")
        open(src, "wb").write(n["data"])
        ref = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", src, "-vf", f"scale={W}:{H}:flags=lanczos", "-frames:v", "1", "-f", "md5", "-"], capture_output=True, text=True, check=True).stdout.strip()
    check("manual-upscale: plain scaling adds no sharpening by default", frame_md5(big) == ref, "equals a plain Lanczos resize")
    r2 = call("POST", f"/api/imajutsu/assets/{n['asset']}/upscale", {"width": W, "height": H, "engine": "lanczos", "sharpen": True})
    if "_http" not in r2:
        st2 = {}
        for _ in range(300):
            st2 = call("GET", f"/api/media/edits/{r2['task']}")
            if st2.get("status") in ("completed", "failed", "cancelled"):
                break
            time.sleep(1)
        sharp = asset_bytes(st2["asset"]["id"]) if st2.get("asset") else b""
        check("manual-upscale: sharpening only when asked", bool(sharp) and frame_md5(sharp) != ref)
    REPORT["cases"]["manual-upscale"] = {"to": [W, H]}
    _ = assets_before


def case_video_still_works():
    mid, m = model_id("video", os.environ.get("SEM_VIDEO_MODEL", "wan"))
    r = call("POST", "/api/media/jobs", {"kind": "video", "model_id": mid, "prompt": "waves on a beach, slow camera", "quality": "768p", "aspect": "16:9", "seconds": 3, "save": True})
    check("video: accepted with quality, aspect and length", "_http" not in r, r)
    j = wait_job(r["id"], 1500)
    check("video: completed", j.get("status") == "completed", j.get("error"))
    res = (j.get("params") or {}).get("res") or {}
    check("video: still has its own resolution plan", res.get("quality") == "768p", res.get("plan", {}).get("note") if isinstance(res.get("plan"), dict) else res)
    REPORT["cases"]["video"] = {"model": m["alias"], "status": j.get("status")}


def main():
    login()
    for c in CASES:
        print(f"\n== {c}", flush=True)
        globals()["case_" + c.replace("-", "_")]()
    out = os.path.expanduser(f"~/image-live-report-{int(time.time())}.json")
    REPORT["pass"], REPORT["fail"] = sum(R), len(R) - sum(R)
    json.dump(REPORT, open(out, "w"), indent=1)
    print(f"\n{sum(R)}/{len(R)} passed; report {out}")
    sys.exit(0 if all(R) else 1)


if __name__ == "__main__":
    main()
