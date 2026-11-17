#!/usr/bin/env python3
"""Real-GPU proof of quality + aspect ratio + Enhance to 2K through a running Semechka instance (run ON the Spark; stdlib only).

usage: res_live.py <base-url> <credentials-file> <account-email> <case> [<case> ...]
cases: h3-landscape-1080-2k  h3-portrait-1080  h3-landscape-1080-5s-person  h3-portrait-1080-person  image-square-1080  image-43-1080  video-43-768
The credentials file holds `email<TAB>password` lines; it is only read, never printed. Every case submits ONE job through the public API, follows its stages, downloads every result file
through the API and measures it with ffprobe. Output: PASS/FAIL lines and a JSON report in ~/res-live-report-<ts>.json (no secrets).
"""
import http.cookiejar
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

BASE, CREDS, EMAIL, CASES = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3], sys.argv[4:]
jar = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
csrf = ""
REPORT = {"base": BASE, "cases": []}


def call(method, path, body=None, raw=False, timeout=120):
    h = {"Content-Type": "application/json", "Origin": BASE}
    if method != "GET" and csrf:
        h["x-csrf-token"] = csrf
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers=h)
    try:
        with op.open(r, timeout=timeout) as x:
            b = x.read()
            return b if raw else (json.loads(b) if b else {})
    except urllib.error.HTTPError as e:
        return {"_http": e.code, "_body": e.read()[:400].decode("utf-8", "replace")}


def login():
    global csrf
    pw = None
    for line in open(CREDS):
        if line.startswith("#") or "\t" not in line:
            continue
        e, p = line.rstrip("\n").split("\t", 1)
        if e == EMAIL:
            pw = p
    assert pw, "account not found in the credentials file"
    r = call("POST", "/api/auth/login", {"email": EMAIL, "password": pw})
    assert "_http" not in r, f"sign-in failed: {r.get('_http')}"
    csrf = call("GET", "/api/me")["csrf"]


def probe(data: bytes, suffix: str) -> dict:
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "f" + suffix)
        open(p, "wb").write(data)
        j = json.loads(subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", p], capture_output=True, text=True, check=True).stdout)
    v = next(s for s in j["streams"] if s["codec_type"] == "video")
    a = next((s for s in j["streams"] if s["codec_type"] == "audio"), None)
    n, _, dn = v["avg_frame_rate"].partition("/")
    return {"w": v["width"], "h": v["height"], "audio": a is not None, "fps": round(float(n) / float(dn or 1), 3) if dn not in ("0", "") else None,
            "dur": round(float(j["format"].get("duration") or 0), 3), "codec": v["codec_name"]}


def mem_avail_gib():
    for ln in open("/proc/meminfo"):
        if ln.startswith("MemAvailable"):
            return round(int(ln.split()[1]) / 1048576, 1)


R = []


def check(name, ok, detail=""):
    R.append(bool(ok))
    print(("PASS  " if ok else "FAIL  ") + name + (f": {detail}" if detail != "" else ""), flush=True)


def model(kind, *needles):
    o = call("GET", f"/api/media/options?kind={kind}")
    for m in o["models"]:
        if all(n.lower() in (m["alias"] + " " + str(m.get("display_name"))).lower() for n in needles):
            return m
    raise SystemExit(f"no {kind} model matching {needles}: " + ", ".join(m["alias"] for m in o["models"]))


def run_job(body, wait_s):
    t0 = time.time()
    mem0 = mem_avail_gib()
    j = call("POST", "/api/media/jobs", body)
    assert "_http" not in j, f"submit refused: {j}"
    jid, last_stage, stages, low = j["id"], None, [], mem0
    while time.time() - t0 < wait_s:
        j = call("GET", f"/api/media/jobs/{jid}")
        st = (j.get("stage"), j["status"], (j.get("progress_text") or "")[:60], round(j["progress"], 2) if isinstance(j.get("progress"), (int, float)) else None)
        low = min(low, mem_avail_gib())
        if st[0] != last_stage:
            last_stage = st[0]
            stages.append({"t": round(time.time() - t0), "stage": st[0], "text": st[2]})
            print(f"   [{round(time.time() - t0):4d}s] stage={st[0]} status={j['status']} {st[2]} progress={st[3]}", flush=True)
        if j["status"] in ("completed", "failed", "cancelled"):
            break
        time.sleep(4)
    return j, {"seconds": round(time.time() - t0), "stages": stages, "mem_available_gib_start": mem0, "mem_available_gib_lowest": low, "mem_available_gib_end": mem_avail_gib()}


SAVE = os.environ.get("RES_LIVE_SAVE_DIR")  # optional: keep every downloaded file (for visual review / benchmark inputs)


def fetch(assets, suffix, case=""):
    out = {}
    for a in assets:
        v = (a.get("params") or {}).get("res", {}).get("variant") or "asset"
        data = call("GET", f"/api/media/assets/{a['id']}/content", raw=True, timeout=600)
        if SAVE:
            os.makedirs(SAVE, exist_ok=True)
            open(os.path.join(SAVE, f"{case}_{v}{suffix}"), "wb").write(data)
        out[v] = {"asset": a["id"], "bytes": len(data), **probe(data, suffix), "res": (a.get("params") or {}).get("res")}
    return out


BOAT = "A paper boat drifts down a rain-soaked street at dusk, soft ambient rain sound"
PERSON = ("Handheld phone footage: a young woman in a chunky cream knit sweater laughs and brushes wind-blown hair from her face on a busy city "
          "sidewalk, shop signs and passing people behind her, natural daylight, street sounds")


def case_video(name, alias_needles, aspect, quality, enh, secs, want, prompt=BOAT):
    print(f"== {name}", flush=True)
    m = model("video", *alias_needles)
    j, meta = run_job({"kind": "video", "model_id": m["id"], "prompt": prompt, "quality": quality, "aspect": aspect,
                       "enhance_2k": enh, "seconds": secs}, 3 * 3600)
    check(f"{name}: completed", j["status"] == "completed", j.get("error"))
    if j["status"] != "completed":
        REPORT["cases"].append({"case": name, **meta, "error": j.get("error")})
        return
    files = fetch(j["assets"], ".mp4", name)
    for var, (w, h) in want.items():
        f = files.get(var)
        check(f"{name}: {var} is {w}x{h}", f and (f["w"], f["h"]) == (w, h), f and f"{f['w']}x{f['h']} ({f['res'].get('method')}, {f['res'].get('scaling')})")
    orig = files.get("original") or files.get("final")
    for var, f in files.items():
        check(f"{name}: {var} has sound", f["audio"], f"{f['codec']}")
        check(f"{name}: {var} keeps frame rate and length", abs(f["fps"] - orig["fps"]) < 0.05 and abs(f["dur"] - orig["dur"]) < 0.3, f"{f['fps']} fps {f['dur']} s vs {orig['fps']} fps {orig['dur']} s")
    post = (j.get("params") or {}).get("res", {}).get("post", {})
    check(f"{name}: post state ok", post.get("state") in ("done", "none"), f"{post.get('state')} {post.get('warnings')}")
    REPORT["cases"].append({"case": name, **meta, "files": files, "post": post})


def case_image(name, alias_needles, aspect, quality, want):
    print(f"== {name}", flush=True)
    m = model("image", *alias_needles)
    j, meta = run_job({"kind": "image", "model_id": m["id"], "prompt": "A red bicycle leaning on a brick wall, morning light", "quality": quality, "aspect": aspect}, 3600)
    check(f"{name}: completed", j["status"] == "completed", j.get("error"))
    if j["status"] != "completed":
        REPORT["cases"].append({"case": name, **meta, "error": j.get("error")})
        return
    files = fetch(j["assets"], ".png")
    f = files.get("final") or next(iter(files.values()))
    check(f"{name}: final is {want[0]}x{want[1]}", (f["w"], f["h"]) == want, f"{f['w']}x{f['h']} ({(f['res'] or {}).get('method')}, {(f['res'] or {}).get('scaling')})")
    REPORT["cases"].append({"case": name, **meta, "files": files})


CASE = {
    "h3-landscape-1080-2k": lambda: case_video("h3-landscape-1080-2k", ["h3"], "16:9", "1080p", True, 2, {"final": (1920, 1080), "enhanced_2k": (2560, 1440)}),
    "h3-portrait-1080": lambda: case_video("h3-portrait-1080", ["h3"], "9:16", "1080p", False, 2, {"final": (1080, 1920)}),
    "h3-landscape-1080-5s-person": lambda: case_video("h3-landscape-1080-5s-person", ["h3"], "16:9", "1080p", False, 5, {"final": (1920, 1080)}, PERSON),
    "h3-portrait-1080-person": lambda: case_video("h3-portrait-1080-person", ["h3"], "9:16", "1080p", False, 2, {"final": (1080, 1920)}, PERSON),
    "video-43-768": lambda: case_video("video-43-768", ["h3"], "4:3", "768p", False, 2, {"final": (1024, 768)}),
    "image-square-1080": lambda: case_image("image-square-1080", ["z-image"], "1:1", "1080p", (1080, 1080)),
    "image-43-1080": lambda: case_image("image-43-1080", ["z-image"], "4:3", "1080p", (1440, 1080)),
}

if __name__ == "__main__":
    login()
    for c in CASES:
        CASE[c]()
    REPORT["pass"], REPORT["total"] = sum(R), len(R)
    p = os.path.expanduser(f"~/res-live-report-{int(time.time())}.json")
    json.dump(REPORT, open(p, "w"), indent=1, default=str)
    print(f"\n{sum(R)}/{len(R)} checks passed; report {p}")
    sys.exit(0 if all(R) else 1)
