"""Fixtures for the workhost unit tests. Containers are replaced by tests/fake_podman.py (a TEST DOUBLE that runs the real
in-container wrapper on the host); everything else (auth, paths, supervisor, store, API) is the real code."""
import contextlib
import os
import secrets
import stat
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
WH = HERE.parent
sys.path.insert(0, str(WH))

from semechka_workhost import auth  # noqa: E402
from semechka_workhost.config import Config  # noqa: E402


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    from semechka_workhost import netcheck
    # the real self-test sends datagrams; unit tests decide the policy state themselves (see test_reaper_*)
    monkeypatch.setattr(netcheck, "egress_policy_active", lambda cfg: (True, "test double"))
    fake = HERE / "fake_podman.py"
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("WH_FAKE_PODMAN_STATE", str(tmp_path / "podman.json"))
    monkeypatch.setenv("WH_FAKE_XRUN", str(WH / "images" / "work" / "xrun.py"))
    monkeypatch.setenv("PYTHONPATH", str(WH))
    c = Config(root=str(tmp_path / "root"), podman=str(fake), python=sys.executable, launcher="fork",
               require_egress_policy=False, allowed_clients=[], exec_kill_grace_s=2, reaper_interval_s=3600,
               research_enabled=False, disk_min_free_gb=0.0, fs_helper_prefix=[])   # helper runs directly (no userns)
    return c


@pytest.fixture
def key():
    return secrets.token_bytes(32)


class Signed:
    """A TestClient wrapper that signs every request exactly as API.md section 1 says."""

    def __init__(self, client, key: bytes):
        self.c, self.key = client, key

    def request(self, method, path, *, params=None, json_body=None, content=None, headers=None, sign=True, key=None,
                ts=None, nonce=None):
        import json as J
        from urllib.parse import urlencode
        q = urlencode(params or {}, doseq=True)
        body = content if content is not None else (J.dumps(json_body).encode() if json_body is not None else b"")
        h = dict(headers or {})
        if json_body is not None:
            h["content-type"] = "application/json"
        if sign:
            k = key or self.key
            t = str(int(ts if ts is not None else time.time()))
            n = nonce or secrets.token_hex(12)
            h.update({"X-WH-Key": auth.key_id(k), "X-WH-Ts": t, "X-WH-Nonce": n,
                      "X-WH-Sig": auth.sign(k, method, path, q, t, n, body)})
        url = path + (f"?{q}" if q else "")
        return self.c.request(method, url, content=body, headers=h)

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.request("POST", path, json_body=body if body is not None else {}, **kw)

    def put(self, path, body=None, **kw):
        return self.request("PUT", path, json_body=body, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)


@pytest.fixture
def api(cfg, key):
    with make_api(cfg, key) as s:
        yield s


@contextlib.contextmanager
def make_api(cfg, key):
    """An app + signed client for tests that need more than one service lifetime (restart tests)."""
    from fastapi.testclient import TestClient

    from semechka_workhost.app import create_app
    logs = []
    app = create_app(cfg, keys={auth.key_id(key): key}, log=lambda ev, **kw: logs.append((ev, kw)))
    with TestClient(app) as client:
        s = Signed(client, key)
        s.app, s.logs, s.svc = app, logs, app.state.svc
        yield s


def run_async(api, fn, *args):
    """Run a coroutine function of the service on the TestClient's event loop."""
    return api.c.portal.call(fn, *args)


def sse_events(text: str) -> list[tuple[str, dict]]:
    import json as J
    out = []
    for block in text.split("\n\n"):
        ev, data = "message", None
        for line in block.splitlines():
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                data = J.loads(line[6:])
        if data is not None:
            out.append((ev, data))
    return out


def new_session(api, ws="w1", instance="inst", **kw):
    r = api.put(f"/v1/workspaces/{ws}", {"instance": instance})
    assert r.status_code == 200, r.text
    r = api.post("/v1/sessions", {"workspace": ws, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def wait_for(fn, timeout=20.0, step=0.1):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = fn()
        if v:
            return v
        time.sleep(step)
    raise AssertionError("condition not met in time")


os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
