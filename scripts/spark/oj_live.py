#!/usr/bin/env python3
"""Real-GPU proof of OpenJutsu at 1080p through Semechka's Studio API (run ON the Spark; stdlib only).
usage: [OJ_ACCEPT_EXPERIMENTAL=1] oj_live.py <base-url> <credentials-file> <account-email> <source.mp4> <reference.png> [quality] [aspect]
Uploads the source video and one reference picture to the person's library, makes a Studio project, generates, follows the stages, downloads every result and measures it with ffprobe."""
import http.cookiejar, json, os, subprocess, sys, tempfile, time, urllib.error, urllib.request

BASE, CREDS, EMAIL, SRC, REF = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]
QUALITY = sys.argv[6] if len(sys.argv) > 6 else "1080p"
ASPECT = sys.argv[7] if len(sys.argv) > 7 else "16:9"
jar = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar)); csrf = ""


def call(method, path, body=None, raw=False, data=None, ctype="application/json", timeout=300):
    h = {"Content-Type": ctype, "Origin": BASE}
    if method != "GET" and csrf: h["x-csrf-token"] = csrf
    payload = data if data is not None else (json.dumps(body).encode() if body is not None else None)
    try:
        with op.open(urllib.request.Request(BASE + path, method=method, data=payload, headers=h), timeout=timeout) as x:
            b = x.read(); return b if raw else (json.loads(b) if b else {})
    except urllib.error.HTTPError as e:
        return {"_http": e.code, "_body": e.read()[:600].decode("utf-8", "replace")}


pw = next(l.rstrip("\n").split("\t", 1)[1] for l in open(CREDS) if not l.startswith("#") and l.startswith(EMAIL + "\t"))
assert "_http" not in call("POST", "/api/auth/login", {"email": EMAIL, "password": pw}); csrf = call("GET", "/api/me")["csrf"]
R = []
def check(n, ok, d=""): R.append(bool(ok)); print(("PASS  " if ok else "FAIL  ") + n + (f": {d}" if d != "" else ""), flush=True)
def up(path, name): 
    r = call("POST", f"/api/media/uploads?name={name}", data=open(path, "rb").read(), ctype="application/octet-stream"); assert "_http" not in r, r; return r
def probe(b, suf):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "f" + suf); open(p, "wb").write(b)
        j = json.loads(subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", p], capture_output=True, text=True, check=True).stdout)
    v = next(s for s in j["streams"] if s["codec_type"] == "video"); a = next((s for s in j["streams"] if s["codec_type"] == "audio"), None)
    n, _, dn = v["avg_frame_rate"].partition("/")
    return {"w": v["width"], "h": v["height"], "audio": a is not None, "fps": round(float(n) / float(dn or 1), 3), "dur": round(float(j["format"].get("duration") or 0), 3)}


src = up(SRC, "oj-src.mp4"); ref = up(REF, "oj-ref.png")
time.sleep(3)
oj = next(m for m in call("GET", "/api/media/options?kind=video")["models"] if m.get("profile") and "openjutsu" in m["alias"].lower())
p = call("POST", "/api/studio/projects", {"source_asset": src["id"]}); assert "_http" not in p, p
spec = {"source_asset": src["id"], "mode": "subject_replacement", "model": oj["id"], "subject": {"text": "the person", "kind": "person", "box": None, "points": []},
        "references": [{"asset": ref["id"], "active": True, "subject": None, "label": "p1"}], "frame": {"aspect": ASPECT, "ratio": None, "lock": True, "treatment": "crop"},
        "resolution": {"preset": QUALITY, "width": None, "height": None, "lock_aspect": True, "enhance_2k": False}}
if os.environ.get("OJ_ACCEPT_EXPERIMENTAL") == "1":   # the Studio's own "run an experimental operation" switch (subject replacement is experimental on OpenJutsu)
    spec["accept_experimental"] = True
r = call("PUT", f"/api/studio/projects/{p['id']}", {"spec": spec}); assert "_http" not in r, r
pl = call("POST", f"/api/studio/projects/{p['id']}/plan", {"spec": spec})
print("plan output:", json.dumps((pl.get("output") or {}).get("finish") or pl.get("output"))[:400], flush=True)
t0 = time.time()
g = call("POST", f"/api/studio/projects/{p['id']}/generate", {"spec": spec}); assert "_http" not in g, g
jid = g["job"]; last = None
while time.time() - t0 < 4 * 3600:
    j = call("GET", f"/api/media/jobs/{jid}")
    st = j.get("stage")
    if st != last: last = st; print(f"   [{round(time.time()-t0):5d}s] stage={st} status={j['status']} {(j.get('progress_text') or '')[:70]}", flush=True)
    if j["status"] in ("completed", "failed", "cancelled"): break
    time.sleep(6)
check("OpenJutsu job completed", j["status"] == "completed", j.get("error"))
if j["status"] == "completed":
    want = {"16:9": (1920, 1080), "9:16": (1080, 1920), "4:3": (1440, 1080), "1:1": (1080, 1080)}[ASPECT] if QUALITY == "1080p" else None
    files = {}
    for a in j["assets"]:
        v = (a.get("params") or {}).get("res", {}).get("variant") or "asset"
        files[v] = probe(call("GET", f"/api/media/assets/{a['id']}/content", raw=True, timeout=900), ".mp4"); files[v]["res"] = (a.get("params") or {}).get("res")
    print(json.dumps(files, indent=1, default=str)[:1500])
    f = files.get("final")
    check("final has the asked-for size", f and want and (f["w"], f["h"]) == want, f and f"{f['w']}x{f['h']}")
    o = files.get("original") or f
    check("sound kept", f and f["audio"] == o["audio"], f and f["audio"])
    check("frame rate and length kept", f and abs(f["fps"] - o["fps"]) < 0.05 and abs(f["dur"] - o["dur"]) < 0.3, f and f"{f['fps']}/{f['dur']} vs {o['fps']}/{o['dur']}")
    print("post:", json.dumps((j.get("params") or {}).get("res", {}).get("post")))
print(f"\n{sum(R)}/{len(R)} passed; wall {round(time.time()-t0)} s")
sys.exit(0 if all(R) else 1)
