"""3D Studio against the REAL Studio3D service on the Spark (CPU job types only: Blender runs there; no GPU model is started).

Skipped unless STUDIO3D_REAL_URL and STUDIO3D_REAL_TOKEN_FILE point at the service (the token file is read by the app, as in production, and never printed):
    STUDIO3D_REAL_URL=http://192.168.20.193:8852 STUDIO3D_REAL_TOKEN_FILE=/path/token STUDIO3D_REAL_RECON_URL=http://192.168.20.193:8850 pytest tests/test_studio3d_real.py
"""
import os
import time
from pathlib import Path

import pytest

from .glbmaker import torus_glb

URL, TOK, RECON = os.environ.get("STUDIO3D_REAL_URL"), os.environ.get("STUDIO3D_REAL_TOKEN_FILE"), os.environ.get("STUDIO3D_REAL_RECON_URL", "")
pytestmark = pytest.mark.skipif(not (URL and TOK), reason="no real Studio3D configured")


@pytest.fixture
def web(app, st, mo):
    from semechka.routers import studio3d as r3d
    st.cfg.studio3d_url, st.cfg.studio3d_token_file, st.cfg.recon3d_url = URL, Path(TOK), RECON
    r3d._status_cache.update(t=0.0, v=None)
    with mo.c:
        yield mo


def wait(web, jid, secs=120):
    end = time.time() + secs
    while time.time() < end:
        j = web.get(f"/api/studio3d/jobs/{jid}").json()
        if j["status"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(1.5)
    raise AssertionError("the real job did not finish in time: " + str(j))


def test_real_status_lists_the_spark_models_and_its_real_memory(web):
    s = web.get("/api/studio3d/status").json()
    assert s["service"]["reachable"], s["service"]
    ids = {m["id"]: m for m in s["models"]}
    assert {"trellis2", "hunyuan21", "hunyuan2mv", "qwen3-vl"} <= set(ids)
    assert s["system"]["avail_gib"] > 0 and 0 <= s["system"]["swap_used_frac"] <= 1 and s["system"]["reserve_gib"] == 16.0
    if RECON:
        assert s["recon"]["reachable"]
        assert any(p["id"] == "balanced" for p in web.get("/api/studio3d/recon/presets").json()["presets"])
    print("real models:", {k: v["installed"] for k, v in ids.items()}, "memory:", s["system"]["avail_gib"], "GiB, swap", s["system"]["swap_used_frac"])


def test_real_blender_refine_export_and_download_of_a_textured_glb(web):
    glb = torus_glb()
    up = web.post("/api/studio3d/uploads?kind=mesh", files=[("files", ("torus.glb", glb, "model/gltf-binary"))])
    assert up.status_code == 200 and up.json()["uploads"], up.text
    mid = up.json()["uploads"][0]["id"]
    j = web.post("/api/studio3d/jobs", json={"type": "refine", "source": {"upload": mid}, "options": {"merge_distance": 0.00001, "smooth_shading": True}, "title": "real torus"}).json()
    assert j["status"] in ("queued", "running")
    done = wait(web, j["id"])
    assert done["status"] == "succeeded", done
    m = done["result"]["meshes"][0]
    assert m["valid"] and m["faces"] == 3136 and m["has_uv"] and m["textured_objects"] == 1 and "baseColor" in m["channels"] and not m["problems"], m
    f = web.get(f"/api/studio3d/jobs/{j['id']}/files/result.glb")
    assert f.status_code == 200 and f.content[:4] == b"glTF" and len(f.content) == m["bytes"]
    assert "/home/" not in str(done)
    e = web.post("/api/studio3d/jobs", json={"type": "export", "format": "obj", "source": {"job": j["id"], "path": "result.glb"}}).json()
    ed = wait(web, e["id"])
    assert ed["status"] == "succeeded" and {x["path"] for x in ed["result"]["files"]} >= {"result.obj"}
    obj = web.get(f"/api/studio3d/jobs/{e['id']}/files/result.obj").content
    assert obj.count(b"\nf ") + (1 if obj.startswith(b"f ") else 0) >= 3136
    s = web.post("/api/studio3d/jobs", json={"type": "scale", "format": "glb", "source": {"job": j["id"], "path": "result.glb"}, "options": {"axis": "longest", "target": 0.6}}).json()
    sd = wait(web, s["id"])
    assert sd["status"] == "succeeded" and abs(max(sd["result"]["meshes"][0]["size"]) - 0.6) < 1e-3
    for rel in ("../result.glb", "result.txt", "nothing.glb"):
        assert web.get(f"/api/studio3d/jobs/{j['id']}/files/{rel}").status_code == 404
    hist = web.get("/api/studio3d/jobs").json()["items"]
    assert {x["id"] for x in hist} >= {j["id"], e["id"], s["id"]}


def test_real_service_refuses_a_bad_mesh_and_the_reason_reaches_the_person(web):
    r = web.post("/api/studio3d/uploads?kind=mesh", files=[("files", ("broken.glb", b"glTF" + b"\0" * 40, "model/gltf-binary"))])
    assert r.status_code == 200
    mid = r.json()["uploads"][0]["id"]
    j = web.post("/api/studio3d/jobs", json={"type": "refine", "source": {"upload": mid}}).json()
    done = wait(web, j["id"])
    assert done["status"] == "failed" and done["error"] and "/home/" not in done["error"]
    print("real failure text:", done["error"][:200])
