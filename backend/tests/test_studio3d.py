"""3D Studio: the routes in front of the Spark's Studio3D service and the photogrammetry service. Both services are doubles that speak their real HTTP
contracts (fake_studio3d.py); the Semechka app, its sessions, CSRF, database and ownership rules are real."""
import json

import httpx
import pytest

from semechka import studio3d_svc
from semechka.routers import studio3d as r3d

from . import fake_studio3d as fx
from .conftest import Server, _free_port, make_user
from .imajutsu_helpers import gradient, jpeg_of, png_of


@pytest.fixture(scope="session")
def s3d_url():
    srv = Server(fx.app, _free_port())
    srv.start()
    yield f"http://127.0.0.1:{srv.port}"
    srv.stop()


@pytest.fixture(scope="session")
def rec_url():
    srv = Server(fx.recon, _free_port())
    srv.start()
    yield f"http://127.0.0.1:{srv.port}"
    srv.stop()


@pytest.fixture
def web(app, st, mo, s3d_url, rec_url, tmp_path):
    """An owner on an install whose 3D Studio points at the two doubles."""
    fx.reset()
    fx.reset_recon()
    tok = tmp_path / "studio3d.token"
    tok.write_text(fx.TOKEN + "\n")
    st.cfg.studio3d_url, st.cfg.studio3d_token_file, st.cfg.recon3d_url = s3d_url, tok, rec_url
    r3d._status_cache.update(t=0.0, v=None)
    mo.s3d, mo.rec = s3d_url, rec_url
    with mo.c:
        yield mo


def ctl(web, path, body=None, base=None):
    return httpx.post((base or web.s3d) + path, json=body or {}).json()


def img(w=512, h=512, seed=0, kind="png"):
    a = gradient(w, h, seed)
    return png_of(a) if kind == "png" else jpeg_of(a)


def up(api, *items, kind="image"):
    files = [("files", (n, d, "image/png" if n.endswith("png") else "application/octet-stream")) for n, d in items]
    return api.post(f"/api/studio3d/uploads?kind={kind}", files=files)


def one_upload(api, name="chair.png", data=None):
    r = up(api, (name, data or img()))
    assert r.status_code == 200, r.text
    return r.json()["uploads"][0]["id"]


def start(api, **b):
    return api.post("/api/studio3d/jobs", json=b)


# ---- availability --------------------------------------------------------------------------------------------------------------------------
def test_off_until_a_service_is_set_up_and_the_navigation_says_why(app, st, mo):
    ops = mo.get("/api/me").json()["ui"]["operations"]["studio3d"]
    assert ops["enabled"] is False and "not set up" in ops["reason"]
    r = mo.get("/api/studio3d/status")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "studio3d_off"
    assert mo.post("/api/studio3d/jobs", json={"type": "refine"}).status_code == 403


def test_on_when_configured(web):
    assert web.get("/api/me").json()["ui"]["operations"]["studio3d"] == {"enabled": True, "reason": ""}


def test_must_be_signed_in(web, app):
    from .conftest import Api
    anon = Api(app)
    assert anon.get("/api/studio3d/status").status_code == 401
    assert anon.get("/api/studio3d/jobs").status_code == 401


def test_missing_token_file_is_a_clear_server_error_not_a_leak(web, st, tmp_path):
    st.cfg.studio3d_token_file = tmp_path / "nope"
    r3d._status_cache.update(t=0.0, v=None)
    r = web.get("/api/studio3d/status").json()
    assert r["service"]["reachable"] is False and "credential is missing" in r["service"]["message"]


# ---- status: real values, honest failure ---------------------------------------------------------------------------------------------------
def test_status_reports_models_and_memory_as_the_service_does(web):
    ctl(web, "/__test/state", {"installed": {"hunyuan21": False}, "memory": {"avail_gib": 18.8, "swap_used_frac": 0.996}})
    r3d._status_cache.update(t=0.0, v=None)
    s = web.get("/api/studio3d/status").json()
    m = {x["id"]: x for x in s["models"]}
    assert m["trellis2"]["installed"] and not m["hunyuan21"]["installed"]
    assert "not installed" in m["hunyuan21"]["problem"] and "/home/" not in m["hunyuan21"]["problem"] and "~/" not in m["hunyuan21"]["problem"]      # the Spark's paths are never shown
    assert s["system"]["avail_gib"] == 18.8 and s["system"]["swap_used_frac"] == 0.996 and s["system"]["reserve_gib"] == 16.0
    assert s["service"]["reachable"] and s["recon"] == {"available": True, "reachable": True}


def test_status_when_the_service_is_down(web, st):
    st.cfg.studio3d_url = "http://127.0.0.1:9"
    r3d._status_cache.update(t=0.0, v=None)
    s = web.get("/api/studio3d/status").json()
    assert s["service"]["reachable"] is False and "not reachable" in s["service"]["message"] and s["models"] == [] and s["system"] is None


# ---- uploads -------------------------------------------------------------------------------------------------------------------------------
def test_upload_checks_type_content_and_size_then_the_service_checks_again(web):
    r = up(web, ("a.png", img()), ("b.jpg", img(kind="jpg")), ("c.txt", b"hello"), ("d.png", b"not a png at all, honestly"), ("small.png", img(100, 100)))
    d = r.json()
    assert [u["name"] for u in d["uploads"]] == ["a.png", "b.jpg"] and d["uploads"][0]["width"] == 512
    msgs = " ".join(e["message"] for e in d["errors"])
    assert "c.txt" in msgs and "d.png" in msgs and "small.png" in msgs and "256" in msgs          # the 100 px file was refused by the SERVICE and its reason is shown
    assert up(web, *[(f"x{i}.png", img()) for i in range(17)]).status_code == 400
    assert up(web, ("m.glb", fx.tiny_glb()), kind="mesh").json()["uploads"][0]["kind"] == "mesh"
    assert up(web, ("m.glb", fx.tiny_glb()), ("n.glb", fx.tiny_glb()), kind="mesh").status_code == 400
    assert up(web, ("m.png", img()), kind="mesh").json()["errors"]


def test_oversize_upload_is_refused_before_it_is_sent(web, monkeypatch):
    monkeypatch.setattr(studio3d_svc, "MAX_UPLOAD", 1000)
    d = up(web, ("big.png", img())).json()
    assert d["uploads"] == [] and "larger than" in d["errors"][0]["message"]
    assert not [c for c in fx.S["calls"] if c["path"] == "/api/uploads"]


# ---- the token ---------------------------------------------------------------------------------------------------------------------------------
def test_the_service_credential_goes_to_the_service_and_nowhere_else(web):
    up(web, ("a.png", img()))
    web.get("/api/studio3d/status")
    calls = [c for c in fx.S["calls"] if c["path"].startswith("/api/") and c["path"] != "/api/health"]
    assert calls and all(c["headers"]["authorization"] == f"Bearer {fx.TOKEN}" for c in calls)
    seen = []
    for url in ("/api/studio3d/status", "/api/studio3d/jobs", "/api/me", "/api/admin/settings"):
        r = web.get(url)
        seen.append(r.text + str(dict(r.headers)))
    assert fx.TOKEN not in " ".join(seen)
    assert not [c for c in fx.R["calls"] if "authorization" in c["headers"]]                       # the photogrammetry service never sees it


# ---- single image jobs -----------------------------------------------------------------------------------------------------------------------------
def test_start_a_trellis_job_and_watch_it_wait_for_memory_then_run_then_finish(web):
    ctl(web, "/__test/state", {"admit": False, "wait_reason": "swap is 100% used (limit 85%)"})
    u = one_upload(web)
    r = start(web, type="trellis2", image=u, seed=7, resolution=512, texture_size=2048)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["status"] == "queued" and j["wait_reason"] == "swap is 100% used (limit 85%)" and j["stage"] == "waiting for memory"
    assert j["title"] == "chair" and j["inputs"][0]["name"] == "chair.png" and j["settings"] == {"seed": 7, "resolution": 512, "texture_size": 2048}
    assert j["provenance"] == "ai_estimate"
    sent = list(fx.S["jobs"].values())[0]
    assert sent["params"] == {"image": u, "seed": 7, "resolution": 512, "texture_size": 2048}
    g = web.get(f"/api/studio3d/jobs/{j['id']}").json()
    assert g["status"] == "queued" and "swap is 100%" in g["wait_reason"] and not g["error"]            # waiting is not an error
    ctl(web, f"/__test/run/{list(fx.S['jobs'])[0]}?progress=0.4")
    g = web.get(f"/api/studio3d/jobs/{j['id']}").json()
    assert g["status"] == "running" and g["progress"] == 0.4 and g["wait_reason"] == "" and g["stage"] == "TRELLIS.2 image to 3D"
    ctl(web, f"/__test/finish/{list(fx.S['jobs'])[0]}", {"textured": True})
    g = web.get(f"/api/studio3d/jobs/{j['id']}").json()
    assert g["status"] == "succeeded" and g["progress"] == 1.0 and g["finished_at"]
    m = g["result"]["meshes"][0]
    assert m["faces"] == 1 and m["valid"] and m["textured_objects"] == 1 and m["channels"] == ["baseColor"]
    assert {f["path"] for f in g["result"]["files"]} == {"result.glb"}


def test_job_inputs_are_validated_before_anything_is_sent(web):
    u = one_upload(web)
    n0 = len([c for c in fx.S["calls"] if c["path"] == "/api/jobs"])
    bad = [dict(type="trellis2"), dict(type="trellis2", image="u_nope"), dict(type="trellis2", image=u, resolution=999), dict(type="hunyuan21", image=u, seed=-1),
           dict(type="trellis2", image=u, texture_size=99), dict(type="nope"), dict(type="refine"), dict(type="refine", source={"upload": u}),            # u is an image, not a mesh
           dict(type="refine", source={"job": "s3_x", "path": "result.glb"}), dict(type="scale", source={"upload": u}, options={"axis": "w", "target": 1})]
    for b in bad:
        r = start(web, **b)
        assert r.status_code in (400, 422), (b, r.status_code, r.text)
    assert len([c for c in fx.S["calls"] if c["path"] == "/api/jobs"]) == n0


def test_a_model_that_is_not_installed_is_refused_with_the_services_reason(web):
    ctl(web, "/__test/state", {"installed": {"trellis2": False}})
    r = start(web, type="trellis2", image=one_upload(web))
    assert r.status_code == 409 and "not available" in r.json()["detail"]["message"] and "/home/" not in r.json()["detail"]["message"]


def test_people_cannot_use_each_others_uploads_or_jobs(web, app):
    u = one_upload(web)
    other = make_user(web, app, "other@example.test")
    assert start(other, type="trellis2", image=u).status_code == 400
    j = start(web, type="trellis2", image=u).json()
    assert other.get(f"/api/studio3d/jobs/{j['id']}").status_code == 404
    assert other.post(f"/api/studio3d/jobs/{j['id']}/cancel").status_code == 404
    assert other.get(f"/api/studio3d/jobs/{j['id']}/log").status_code == 404
    assert other.get(f"/api/studio3d/jobs/{j['id']}/files/result.glb").status_code == 404
    assert other.delete(f"/api/studio3d/jobs/{j['id']}").status_code == 404
    assert other.get("/api/studio3d/jobs").json()["items"] == []
    assert other.get("/api/studio3d/jobs?scope=all").status_code == 403
    mine = web.get("/api/studio3d/jobs?scope=all").json()["items"]                                          # the owner is an administrator
    assert [x["id"] for x in mine] == [j["id"]] and mine[0]["person"] == "Olga Owner"
    assert web.get("/api/studio3d/jobs").json()["items"][0].get("person") is None
    assert web.get(f"/api/studio3d/jobs/{j['id']}").status_code == 200


def test_admin_can_read_and_cancel_someone_elses_job(web, app):
    other = make_user(web, app, "other@example.test")
    u = one_upload(other)
    j = start(other, type="trellis2", image=u).json()
    assert web.get(f"/api/studio3d/jobs/{j['id']}").json()["person"] == "other"
    assert web.post(f"/api/studio3d/jobs/{j['id']}/cancel").json()["status"] == "cancelled"
    assert other.get(f"/api/studio3d/jobs/{j['id']}").json()["status"] == "cancelled"


def test_cancel_and_remove_from_history(web):
    j = start(web, type="hunyuan21", image=one_upload(web)).json()
    assert web.delete(f"/api/studio3d/jobs/{j['id']}").status_code == 409                                  # not while it is running
    c = web.post(f"/api/studio3d/jobs/{j['id']}/cancel").json()
    assert c["status"] == "cancelled" and c["finished_at"]
    assert web.post(f"/api/studio3d/jobs/{j['id']}/cancel").json()["status"] == "cancelled"               # idempotent
    assert web.delete(f"/api/studio3d/jobs/{j['id']}").json() == {"ok": True}
    assert web.get("/api/studio3d/jobs").json()["items"] == [] and web.get(f"/api/studio3d/jobs/{j['id']}").status_code == 404


def test_failed_job_shows_a_readable_error_without_the_spark_paths(web):
    j = start(web, type="trellis2", image=one_upload(web)).json()
    ctl(web, f"/__test/fail/{list(fx.S['jobs'])[0]}", {})
    g = web.get(f"/api/studio3d/jobs/{j['id']}").json()
    assert g["status"] == "failed" and "CUDA out of memory" in g["error"] and "/home/" not in g["error"]
    assert "/home/" not in str(web.get(f"/api/studio3d/jobs/{j['id']}/log").json())


def test_history_is_paged_newest_first_and_keeps_what_was_stored_when_the_service_is_down(web, st):
    ids = []
    for i in range(3):
        ids.append(start(web, type="trellis2", image=one_upload(web, f"p{i}.png")).json()["id"])
        web.post(f"/api/studio3d/jobs/{ids[-1]}/cancel")
    p1 = web.get("/api/studio3d/jobs?limit=2").json()
    p2 = web.get("/api/studio3d/jobs?limit=2", params={"before": p1["next"]}).json()
    assert [x["id"] for x in p1["items"] + p2["items"]] == ids[::-1] and p2["next"] is None
    st.cfg.studio3d_url = "http://127.0.0.1:9"
    d = web.get("/api/studio3d/jobs").json()
    assert [x["id"] for x in d["items"]] == ids[::-1] and all(x["status"] == "cancelled" for x in d["items"])
    # an unfinished job read while the service is away keeps its stored status and says the service could not be asked
    st.cfg.studio3d_url = web.s3d
    j = start(web, type="trellis2", image=one_upload(web)).json()
    st.cfg.studio3d_url = "http://127.0.0.1:9"
    d = web.get("/api/studio3d/jobs").json()
    assert d["service_down"] and d["items"][0]["id"] == j["id"] and d["items"][0]["status"] == "queued" and d["items"][0]["service_down"]


def test_limits_per_person(web, monkeypatch):
    monkeypatch.setattr(r3d, "MAX_ACTIVE", 2)
    u = one_upload(web)
    assert start(web, type="trellis2", image=u).status_code == 200
    assert start(web, type="trellis2", image=u).status_code == 200
    r = start(web, type="trellis2", image=u)
    assert r.status_code == 429 and r.json()["detail"]["code"] == "too_many_active"
    monkeypatch.setattr(r3d, "MAX_ACTIVE", 50)
    monkeypatch.setattr(r3d, "JOBS_PER_HOUR", 3)
    assert start(web, type="trellis2", image=u).status_code == 200
    assert start(web, type="trellis2", image=u).status_code == 429


# ---- multiview ------------------------------------------------------------------------------------------------------------------------------
def test_hunyuan2mv_takes_a_fixed_view_set(web):
    ids = {k: one_upload(web, f"{k}.png", img(seed=i)) for i, k in enumerate(("front", "back", "left", "right", "top"))}
    assert start(web, type="hunyuan2mv", views={"front": ids["front"], "back": ids["back"], "left": ids["left"]}).status_code == 400
    r = start(web, type="hunyuan2mv", views={"front": ids["front"], "back": ids["front"], "left": ids["left"], "right": ids["right"]})
    assert r.status_code == 400 and "own picture" in r.json()["detail"]["message"]
    assert start(web, type="hunyuan2mv", views={**{k: ids[k] for k in ("front", "back", "left", "right")}, "bottom": ids["top"]}).status_code == 400
    ok = start(web, type="hunyuan2mv", views={k: ids[k] for k in ("front", "back", "left", "right", "top")}, seed=3)
    assert ok.status_code == 200, ok.text
    assert {i["slot"] for i in ok.json()["inputs"]} == {"front", "back", "left", "right", "top"} and ok.json()["title"] == "front"
    assert set(list(fx.S["jobs"].values())[0]["params"]["views"]) == {"front", "back", "left", "right", "top"}


# ---- reference analysis -----------------------------------------------------------------------------------------------------------------------------
def test_reference_analysis_returns_the_models_table_and_its_reasoning_unaltered(web):
    ids = [one_upload(web, f"r{i}.png", img(seed=i)) for i in range(3)]
    assert start(web, type="analyze_references", images=[]).status_code == 400
    assert start(web, type="analyze_references", images=ids * 8).status_code in (200, 400, 422)         # repeated ids collapse; at most 16 distinct
    j = start(web, type="analyze_references", images=ids, subject="a motorbike", question="Can it be rebuilt?").json()
    assert j["type"] == "analyze_references" and j["provenance"] == "ai_analysis" and j["title"] == "3 photos of a motorbike"
    jid = [k for k, v in fx.S["jobs"].items() if v["params"].get("subject") == "a motorbike"][0]
    ctl(web, f"/__test/finish/{jid}", {})
    g = web.get(f"/api/studio3d/jobs/{j['id']}").json()
    a = g["result"]["analysis"]
    assert g["status"] == "succeeded" and a["data"]["overall"]["recommended_method"] == "multiview_generation" and a["data"]["images"][0]["view"] == "front"
    assert a["reasoning"] == "The first photo shows a front view." and a["seconds"] == 41.2
    # prose around the JSON is tolerated, text that is not JSON is shown as text, never turned into a table
    j2 = start(web, type="analyze_references", images=ids[:1]).json()
    jid2 = [k for k in fx.S["jobs"] if k != jid][-1]
    ctl(web, f"/__test/finish/{jid2}", {"text": "I cannot tell from one photo."})
    a2 = web.get(f"/api/studio3d/jobs/{j2['id']}").json()["result"]["analysis"]
    assert a2["data"] is None and a2["text"] == "I cannot tell from one photo."


# ---- mesh tools and downloads ---------------------------------------------------------------------------------------------------------------------------
def test_mesh_tools_run_on_an_opened_file_and_on_an_earlier_result_and_download_streams(web):
    m = up(web, ("part.glb", fx.tiny_glb(True)), kind="mesh").json()["uploads"][0]["id"]
    j = start(web, type="refine", source={"upload": m}, options={"merge_distance": 0.0001, "decimate_ratio": 0.5}).json()
    assert j["provenance"] == "file" and j["title"] == "part" and j["inputs"] == [{"name": "part.glb"}]
    sid = list(fx.S["jobs"])[0]
    assert fx.S["jobs"][sid]["params"]["options"] == {"merge_distance": 0.0001, "decimate_ratio": 0.5} and fx.S["jobs"][sid]["params"]["source"] == {"upload": m}
    ctl(web, f"/__test/finish/{sid}", {"textured": True})
    g = web.get(f"/api/studio3d/jobs/{j['id']}").json()
    assert g["status"] == "succeeded"
    f = web.get(f"/api/studio3d/jobs/{j['id']}/files/result.glb")
    assert f.status_code == 200 and f.content == fx.tiny_glb(True) and f.headers["content-type"] == "model/gltf-binary" and f.headers["content-disposition"].startswith("inline")
    assert fx.TOKEN not in str(dict(f.headers)) and f.headers["x-content-type-options"] == "nosniff"
    assert web.get(f"/api/studio3d/jobs/{j['id']}/files/result.glb?download=1").headers["content-disposition"] == 'attachment; filename="result.glb"'
    # an OBJ export of that result: a child job whose source is the earlier job
    e = start(web, type="export", format="obj", source={"job": j["id"], "path": "result.glb"})
    assert e.status_code == 200, e.text
    assert e.json()["inputs"][0]["name"] == "part" and fx.S["jobs"][list(fx.S["jobs"])[1]]["params"]["source"] == {"job": sid, "path": "result.glb"}
    ctl(web, f"/__test/finish/{list(fx.S['jobs'])[1]}", {})
    eg = web.get(f"/api/studio3d/jobs/{e.json()['id']}").json()
    assert {x["path"] for x in eg["result"]["files"]} == {"result.obj", "result.mtl"} and eg["parent"] == j["id"]
    assert web.get(f"/api/studio3d/jobs/{e.json()['id']}/files/result.obj").content.startswith(b"o tri")


def test_file_route_only_serves_files_the_job_listed(web):
    j = start(web, type="refine", source={"upload": up(web, ("p.glb", fx.tiny_glb()), kind="mesh").json()["uploads"][0]["id"]}).json()
    ctl(web, f"/__test/finish/{list(fx.S['jobs'])[0]}", {})
    web.get(f"/api/studio3d/jobs/{j['id']}")
    base = f"/api/studio3d/jobs/{j['id']}/files/"
    for rel in ("../result.glb", "..%2Fresult.glb", "result.glb/../../x.glb", "%2e%2e/etc/passwd", "etc/passwd", "result.txt", "other.glb", "/etc/passwd", "result.glb%00.png", ".hidden.glb"):
        assert web.get(base + rel).status_code == 404, rel
    assert web.get(base + "result.glb").status_code == 200


def test_mesh_option_validation(web):
    m = up(web, ("p.glb", fx.tiny_glb()), kind="mesh").json()["uploads"][0]["id"]
    for t, o in (("refine", {"evil": 1}), ("refine", {"decimate_ratio": 5}), ("refine", {"merge_distance": "x"}), ("scale", {}), ("scale", {"axis": "x"}), ("scale", {"axis": "x", "target": -3}),
                 ("uv", {"angle_limit_deg": 200}), ("export", {"x": 1})):
        r = start(web, type=t, source={"upload": m}, options=o)
        assert r.status_code == 400, (t, o, r.text)
    assert start(web, type="scale", source={"upload": m}, options={"axis": "longest", "target": 0.6}).status_code == 200


# ---- photo reconstruction -----------------------------------------------------------------------------------------------------------------------------------
def photos(n):
    return [("files", (f"IMG_{i:03d}.jpg", img(640, 480, i, "jpg"), "image/jpeg")) for i in range(n)]


def test_photo_reconstruction_from_project_to_measured_label(web, app):
    p = web.post("/api/studio3d/recon/projects", json={"name": "Surron LBX"}).json()
    pid = p["id"]
    assert web.get("/api/studio3d/recon/presets").json()["presets"][1] == {"id": "balanced", "label": "Balanced", "summary": "Practical quality."}
    r = web.post(f"/api/studio3d/recon/projects/{pid}/images", files=photos(5) + [("files", ("notes.txt", b"hi", "text/plain"))]).json()
    assert len(r["added"]) == 5 and "notes.txt" in r["errors"][0]["message"]
    too_few = web.post(f"/api/studio3d/recon/projects/{pid}/jobs", json={"preset": "fast"})
    assert too_few.status_code == 400 and "at least 8" in too_few.json()["detail"]["message"]
    web.post(f"/api/studio3d/recon/projects/{pid}/images", files=photos(5))
    d = web.get(f"/api/studio3d/recon/projects/{pid}").json()
    assert d["image_count"] == 10 and d["images"][0]["name"] == "IMG_000.jpg"
    assert web.get(f"/api/studio3d/recon/projects/{pid}/images/{d['images'][0]['id']}/thumb").headers["content-type"] == "image/jpeg"
    assert web.patch(f"/api/studio3d/recon/projects/{pid}/images/{d['images'][0]['id']}", json={"excluded": True}).json()["excluded"] is True
    j = web.post(f"/api/studio3d/recon/projects/{pid}/jobs", json={"preset": "balanced"}).json()
    assert j["kind"] == "recon" and j["status"] == "queued" and j["provenance"] == "photos" and j["title"] == "Surron LBX"
    rid = list(fx.R["jobs"])[0]
    ctl(web, f"/__test/run/{rid}?done=3&frac=0.5", base=web.rec)
    g = web.get(f"/api/studio3d/jobs/{j['id']}").json()
    assert g["status"] == "running" and g["stage"] == "Dense geometry" and abs(g["progress"] - 0.35) < 1e-6
    assert [s["status"] for s in g["stages"]][:5] == ["done", "done", "done", "running", "pending"] and g["stages"][3]["label"] == "Dense geometry"
    ctl(web, f"/__test/finish/{rid}", base=web.rec)
    g = web.get(f"/api/studio3d/jobs/{j['id']}").json()
    assert g["status"] == "succeeded" and g["progress"] == 1.0
    rc = g["recon"]
    assert rc["scale"]["status"] == "unscaled" and rc["scale"]["label"].startswith("Unscaled") and rc["scale"]["validated"] is False
    assert rc["photos_registered"] == 30 and rc["photos_total"] == 31 and rc["reprojection_error_px"] == 0.32 and "/home/" not in json.dumps(rc)
    assert g["view_file"] == "model_preview.glb" and g["result"]["meshes"][0]["faces"] == 345685 and g["result"]["meshes"][0]["textured_objects"] == 1
    f = web.get(f"/api/studio3d/jobs/{j['id']}/files/model.glb")
    assert f.status_code == 200 and f.content == fx.tiny_glb(True)
    assert web.get(f"/api/studio3d/jobs/{j['id']}/files/report.md").status_code == 404                       # only meshes, textures and images are downloads
    other = make_user(web, app, "other@example.test")
    assert other.get(f"/api/studio3d/recon/projects/{pid}").status_code == 404
    assert other.post(f"/api/studio3d/recon/projects/{pid}/jobs", json={}).status_code == 404
    assert other.post(f"/api/studio3d/recon/projects/{pid}/images", files=photos(1)).status_code == 404
    assert other.get(f"/api/studio3d/recon/projects/{pid}/images/i_001/thumb").status_code == 404
    assert other.get("/api/studio3d/recon/projects").json()["items"] == []
    assert [x["id"] for x in web.get("/api/studio3d/recon/projects").json()["items"]] == [pid]


def test_validated_scale_is_labelled_measured_and_an_unvalidated_one_is_not(web):
    for status, unit, start_with in (("calibrated_validated", "m", "Measured"), ("calibrated", "m", "Scaled from"), ("unscaled", "arbitrary", "Unscaled")):
        fx.R["scale_status"], fx.R["unit"] = status, unit
        pid = web.post("/api/studio3d/recon/projects", json={"name": "x"}).json()["id"]
        web.post(f"/api/studio3d/recon/projects/{pid}/images", files=photos(9))
        j = web.post(f"/api/studio3d/recon/projects/{pid}/jobs", json={}).json()
        rid = [k for k, v in fx.R["jobs"].items() if v["project_id"] == pid][0]
        ctl(web, f"/__test/finish/{rid}", base=web.rec)
        assert web.get(f"/api/studio3d/jobs/{j['id']}").json()["recon"]["scale"]["label"].startswith(start_with)


def test_photo_upload_limits(web, monkeypatch):
    pid = web.post("/api/studio3d/recon/projects", json={"name": "x"}).json()["id"]
    assert web.post(f"/api/studio3d/recon/projects/{pid}/images", files=photos(41)).status_code == 400
    monkeypatch.setattr(r3d, "MAX_PROJECT_PHOTOS", 6)
    web.post(f"/api/studio3d/recon/projects/{pid}/images", files=photos(5))
    assert web.post(f"/api/studio3d/recon/projects/{pid}/images", files=photos(3)).status_code == 400


def test_recon_cancel(web):
    pid = web.post("/api/studio3d/recon/projects", json={"name": "x"}).json()["id"]
    web.post(f"/api/studio3d/recon/projects/{pid}/images", files=photos(9))
    j = web.post(f"/api/studio3d/recon/projects/{pid}/jobs", json={}).json()
    assert web.post(f"/api/studio3d/jobs/{j['id']}/cancel").json()["status"] == "cancelled"


def test_schema_tables_are_registered_for_rollback():
    from semechka.migrations import UNVERSIONED_TABLES
    assert {"studio3d_jobs", "studio3d_uploads", "studio3d_projects"} <= set(UNVERSIONED_TABLES)
