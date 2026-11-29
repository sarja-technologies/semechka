"""Workspaces, files, sessions, capacity, disk watchdog and the reaper through the signed API (podman is a test double)."""
import json
import os
import time

import pytest
from conftest import make_api, new_session, run_async


def _fake_containers(cfg_env=None):
    with open(os.environ["WH_FAKE_PODMAN_STATE"]) as f:
        return json.load(f)["containers"]


def test_error_shape_and_unknown_ids(api):
    for path in ("/v1/sessions/s-nothex", "/v1/sessions/s-" + "0" * 24, "/v1/exec/x-" + "0" * 24, "/v1/workspaces/nope"):
        r = api.get(path)
        assert r.status_code == 404 and set(r.json()["detail"]) == {"code", "message"}
    r = api.put("/v1/workspaces/bad.id", {"instance": "i"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "bad_request"
    r = api.request("POST", "/v1/sessions", content=b"{not json", headers={"content-type": "application/json"})
    assert r.status_code == 400


def test_body_limit(cfg, key):
    cfg.body_max_bytes = 1000
    with make_api(cfg, key) as api:
        api.put("/v1/workspaces/w1", {"instance": "inst"})
        r = api.request("PUT", "/v1/workspaces/w1/file", params={"path": "a"}, content=b"x" * 2000)
        assert r.status_code == 413


def test_workspace_lifecycle(api, cfg):
    r = api.put("/v1/workspaces/w1", {"instance": "salted", "quota_mb": 10 ** 9}).json()
    assert r["created"] and r["quota_mb"] == cfg.quota_max_mb
    assert api.put("/v1/workspaces/w1", {"instance": "salted"}).json()["created"] is False
    r = api.put("/v1/workspaces/w1", {"instance": "roasted"})
    assert r.status_code == 409                               # ids are not shared between instances
    assert (cfg.ws_root / "salted" / "w1").is_dir()
    assert oct((cfg.ws_root / "salted" / "w1").stat().st_mode & 0o777) == "0o700"
    s = api.post("/v1/sessions", {"workspace": "w1"}).json()
    assert api.get("/v1/workspaces/w1").json()["sessions_open"] == 1
    r = api.delete("/v1/workspaces/w1")
    assert r.status_code == 409
    assert api.delete("/v1/workspaces/w1", params={"force": "1"}).json()["deleted"]
    assert api.get(f"/v1/sessions/{s['id']}").json()["state"] == "closed"
    assert not (cfg.ws_root / "salted" / "w1").exists()


def test_files_through_the_api(api, cfg, tmp_path):
    api.put("/v1/workspaces/w1", {"instance": "inst"})
    r = api.request("PUT", "/v1/workspaces/w1/file", params={"path": "/work/src/a.txt"}, content=b"hello")
    assert r.status_code == 200 and r.json()["size"] == 5
    r = api.get("/v1/workspaces/w1/file", params={"path": "src/a.txt"})
    assert r.content == b"hello" and r.headers["x-wh-size"] == "5" and r.headers["x-wh-truncated"] == "0"
    r = api.get("/v1/workspaces/w1/file", params={"path": "src/a.txt", "max_bytes": 2})
    assert r.content == b"he" and r.headers["x-wh-truncated"] == "1"
    assert [e["path"] for e in api.get("/v1/workspaces/w1/tree", params={"depth": 2}).json()["entries"]] == ["src", "src/a.txt"]
    assert api.post("/v1/workspaces/w1/move", {"from": "src/a.txt", "to": "b.txt"}).status_code == 200
    for p in ("../secret", "src/../../x", "/etc/passwd"):
        r = api.get("/v1/workspaces/w1/file", params={"path": p})
        assert r.status_code == 400 and r.json()["detail"]["code"] == "bad_request", p
        r = api.request("PUT", "/v1/workspaces/w1/file", params={"path": p}, content=b"x")
        assert r.status_code == 400, p
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "s.txt").write_text("secret")
    os.symlink(outside, cfg.ws_root / "inst" / "w1" / "esc")
    assert api.get("/v1/workspaces/w1/file", params={"path": "esc/s.txt"}).status_code in (400, 404)
    assert api.request("PUT", "/v1/workspaces/w1/file", params={"path": "esc/n.txt"}, content=b"x").status_code in (400, 404, 409)
    assert not (outside / "n.txt").exists()
    assert api.delete("/v1/workspaces/w1/file", params={"path": "b.txt"}).json()["kind"] == "file"


def test_quota_is_enforced(cfg, key):
    cfg.quota_min_mb = 1
    with make_api(cfg, key) as api:
        api.put("/v1/workspaces/w1", {"instance": "inst", "quota_mb": 1})
        assert api.request("PUT", "/v1/workspaces/w1/file", params={"path": "a"}, content=b"x" * 600_000).status_code == 200
        r = api.request("PUT", "/v1/workspaces/w1/file", params={"path": "b"}, content=b"x" * 600_000)
        assert r.status_code == 507 and r.json()["detail"]["code"] == "quota_exceeded"


def test_session_argv_limits_and_labels(api, cfg):
    s = new_session(api, mem_mb=10 ** 6, cpus=99, ttl_s=10 ** 9, labels={"run": "wr_1", "turn": "t-3"})
    t = cfg.templates["work"]
    assert s["mem_mb"] == t.mem_max and s["cpus"] == t.cpus_max and s["ttl_s"] == cfg.ttl_max and s["network"] == "none"
    c = _fake_containers()[f"swk-{s['id']}"]
    a = c["argv"]
    assert a[a.index("--memory") + 1] == f"{t.mem_max}m" and a[a.index("--memory-swap") + 1] == f"{t.mem_max}m"
    assert c["labels"]["semechka.session"] == s["id"] and c["labels"]["semechka.l.run"] == "wr_1"
    assert api.get("/v1/sessions", params={"label": "run=wr_1"}).json()["sessions"][0]["id"] == s["id"]
    assert api.get("/v1/sessions", params={"label": "run=other"}).json()["sessions"] == []
    for bad in ({"template": "root"}, {"network": "host"}, {"labels": {"BAD KEY": "x"}}, {"mem_mb": "lots"}):
        r = api.post("/v1/sessions", {"workspace": "w1", **bad})
        assert r.status_code == 400, bad


def test_browser_template_forces_egress_and_needs_the_policy(cfg, key):
    with make_api(cfg, key) as api:
        s = new_session(api, template="browser")
        assert s["network"] == "egress"
        api.svc.sessions.egress_ok = False
        r = api.post("/v1/sessions", {"workspace": "w1", "template": "browser"})
        assert r.status_code == 503 and r.json()["detail"]["code"] == "egress_unavailable"
        r = api.post("/v1/sessions", {"workspace": "w1", "network": "egress"})
        assert r.status_code == 503
        assert api.post("/v1/sessions", {"workspace": "w1"}).status_code == 201   # offline still works


def test_browser_route_validates_and_reports_a_silent_browser(api):
    w = new_session(api)
    assert api.post(f"/v1/sessions/{w['id']}/browser", {"action": "goto", "url": "https://example.com"}).status_code == 400
    b = api.post("/v1/sessions", {"workspace": "w1", "template": "browser"}).json()
    for bad in ({"action": "eval"}, {"action": "goto", "url": 5}, {"action": "click", "x": True}, {"action": "goto", "js": "x"}):
        r = api.post(f"/v1/sessions/{b['id']}/browser", bad)
        assert r.status_code == 400, bad
    r = api.post(f"/v1/sessions/{b['id']}/browser", {"action": "screenshot"})
    assert r.status_code == 502 and r.json()["detail"]["code"] == "runtime_error"   # the fake has no browser


def test_template_not_installed(cfg, key, monkeypatch):
    monkeypatch.setenv("WH_FAKE_IMAGES", "localhost/semechka-work:1")
    with make_api(cfg, key) as api:
        api.put("/v1/workspaces/w1", {"instance": "inst"})
        r = api.post("/v1/sessions", {"workspace": "w1", "template": "browser"})
        assert r.status_code == 503 and r.json()["detail"]["code"] == "template_unavailable"
        cap = api.get("/v1/capacity").json()
        assert cap["templates"] == ["work"] and not cap["browser"] and any("browser" in p for p in cap["problems"])


def test_capacity_limits(cfg, key):
    cfg.max_running = 2
    with make_api(cfg, key) as api:
        new_session(api)
        api.post("/v1/sessions", {"workspace": "w1"})
        r = api.post("/v1/sessions", {"workspace": "w1"})
        assert r.status_code == 503 and r.json()["detail"]["code"] == "capacity"
        cap = api.get("/v1/capacity").json()
        assert cap["running"] == 2 and not cap["accepting"]
    cfg.max_running, cfg.mem_budget_mb = 6, 3000
    with make_api(cfg, key) as api:
        r = api.post("/v1/sessions", {"workspace": "w1", "mem_mb": 2048})
        assert r.status_code == 503                         # 2 x 1024 already reserved + 2048 > 3000


def test_container_start_failure_is_reported(cfg, key, monkeypatch):
    with make_api(cfg, key) as api:
        api.put("/v1/workspaces/w1", {"instance": "inst"})
        monkeypatch.setenv("WH_FAKE_RUN_FAIL", "1")
        r = api.post("/v1/sessions", {"workspace": "w1"})
        assert r.status_code == 502 and r.json()["detail"]["code"] == "runtime_error"
        assert api.get("/v1/capacity").json()["running"] == 0


def test_disk_watchdog_refuses_new_work(cfg, key):
    with make_api(cfg, key) as api:
        s = new_session(api)
        cfg.disk_min_free_gb = 10 ** 9
        r = api.post("/v1/sessions", {"workspace": "w1"})
        assert r.status_code == 507 and r.json()["detail"]["code"] == "disk_low"
        r = api.post(f"/v1/sessions/{s['id']}/exec", {"argv": ["true"]})
        assert r.status_code == 507
        r = api.request("PUT", "/v1/workspaces/w1/file", params={"path": "a"}, content=b"x")
        assert r.status_code == 507
        cap = api.get("/v1/capacity").json()
        assert not cap["accepting"] and any("Disk" in p for p in cap["problems"])
        assert api.get("/v1/workspaces/w1/tree").status_code == 200       # reading still works


def test_reaper_expires_idles_finds_lost_and_removes_orphans(api, cfg):
    exp = new_session(api, ttl_s=60)
    idle = api.post("/v1/sessions", {"workspace": "w1"}).json()
    lost = api.post("/v1/sessions", {"workspace": "w1"}).json()
    keep = api.post("/v1/sessions", {"workspace": "w1"}).json()
    st = api.svc.store
    st._x("UPDATE sessions SET deadline=? WHERE id=?", (time.time() - 1, exp["id"]))
    st._x("UPDATE sessions SET last_used_at=? WHERE id=?", (time.time() - cfg.idle_close_s - 5, idle["id"]))
    path = os.environ["WH_FAKE_PODMAN_STATE"]
    data = json.load(open(path))
    data["containers"].pop(f"swk-{lost['id']}")
    data["containers"]["swk-s-orphan"] = {"labels": {"semechka.work": "1", "semechka.session": "s-orphan"},
                                          "state": "running", "volume": "", "argv": []}
    json.dump(data, open(path, "w"))
    stats = run_async(api, api.svc.sessions.reap)
    assert stats == {"expired": 1, "idle": 1, "exited": 0, "lost": 1, "orphans": 1}
    states = {s["id"]: s["state"] for s in api.get("/v1/sessions").json()["sessions"]}
    assert states == {exp["id"]: "expired", idle["id"]: "idle_closed", lost["id"]: "lost", keep["id"]: "running"}
    assert set(_fake_containers()) == {f"swk-{keep['id']}"}
    assert api.get(f"/v1/sessions/{exp['id']}").json()["end_reason"] == "deadline"


def test_reaper_closes_networked_sessions_when_the_egress_policy_disappears(cfg, key, monkeypatch):
    from semechka_workhost import netcheck
    cfg.require_egress_policy = True
    with make_api(cfg, key) as api:
        off = new_session(api)
        on = api.post("/v1/sessions", {"workspace": "w1", "network": "egress"}).json()
        monkeypatch.setattr(netcheck, "egress_policy_active", lambda c: (False, "table missing"))
        run_async(api, api.svc.sessions.reap)
        assert api.get(f"/v1/sessions/{on['id']}").json()["state"] == "closed"
        assert api.get(f"/v1/sessions/{off['id']}").json()["state"] == "running"
        cap = api.get("/v1/capacity").json()
        assert cap["egress"] is False and any("table missing" in p for p in cap["problems"])
        assert any(ev == "egress_policy_lost" for ev, _ in api.logs)


def test_startup_reconcile_after_restart(cfg, key):
    with make_api(cfg, key) as api:
        s = new_session(api)
    path = os.environ["WH_FAKE_PODMAN_STATE"]
    data = json.load(open(path))
    data["containers"][f"swk-{s['id']}"]["state"] = "exited"
    json.dump(data, open(path, "w"))
    with make_api(cfg, key) as api2:
        assert api2.get(f"/v1/sessions/{s['id']}").json()["state"] == "exited"
        started = [kw for ev, kw in api2.logs if ev == "started"][0]
        assert started["reconcile"]["exited"] == 1


def test_logs_carry_no_secrets_or_file_contents(api, key):
    api.put("/v1/workspaces/w1", {"instance": "inst"})
    api.request("PUT", "/v1/workspaces/w1/file", params={"path": "a.txt"}, content=b"SUPER-SECRET-CONTENT")
    s = api.post("/v1/sessions", {"workspace": "w1"}).json()
    api.post(f"/v1/sessions/{s['id']}/exec", {"argv": ["echo", "ARGV-SECRET"], "env": {"TOKEN": "ENV-SECRET"}})
    time.sleep(1)
    blob = json.dumps(api.logs, default=str)
    for needle in ("SUPER-SECRET-CONTENT", "ARGV-SECRET", "ENV-SECRET", key.hex()):
        assert needle not in blob
