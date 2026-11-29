"""tests/work2_devserver.py, started the way the web end-to-end tests start it (a separate process, port from argv), drives the
scripted research run through its real HTTP API: a written plan with three researchers, an approval in Ask mode, sources,
an artifact and a cited answer. Keeps the dev server from rotting and proves it never prints the password."""
from __future__ import annotations

import json
import os
import queue
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx

from .conftest import _free_port

BACKEND = Path(__file__).resolve().parents[1]
BASE = "/api/work/v2"


def _wait(fn, timeout, what):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            v = fn()
        except httpx.TransportError:
            v = None
        if v:
            return v
        time.sleep(0.2)
    raise AssertionError(f"timed out waiting for {what}")


def test_devserver_serves_the_scripted_research_run(tmp_path):
    port = _free_port()
    data = tmp_path / "devdata"
    env = {**os.environ, "PYTHONPATH": str(BACKEND)}
    proc = subprocess.Popen([sys.executable, "-m", "tests.work2_devserver", "--port", str(port), "--data", str(data),
                             "--speed", "0"], cwd=BACKEND, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    lines: queue.Queue = queue.Queue()
    out: list[str] = []
    threading.Thread(target=lambda: [lines.put(x) for x in proc.stdout], daemon=True).start()
    c: dict = {}
    try:
        cred = None
        end = time.monotonic() + 90
        while cred is None and time.monotonic() < end and proc.poll() is None:
            try:
                line = lines.get(timeout=1)
            except queue.Empty:
                continue
            out.append(line)
            if line.startswith("CREDENTIALS "):
                cred = Path(line.split(" ", 1)[1].strip())
        assert cred is not None, "".join(out)[-3000:]
        assert f"PORT {port}\n" in out
        assert stat.S_IMODE(cred.stat().st_mode) == 0o600
        c = json.loads(cred.read_text())
        assert c["url"] == f"http://127.0.0.1:{port}" and c["profile_id"] and c["project_id"]

        http = httpx.Client(base_url=c["url"], timeout=30)
        _wait(lambda: http.get("/api/health").status_code < 500, 30, "the server answering")
        assert http.post("/api/auth/login", json={"email": c["email"], "password": c["password"]}).status_code == 200
        h = {"x-csrf-token": http.get("/api/me").json()["csrf"]}
        conv = http.post(f"{BASE}/conversations", headers=h, json={"profile_id": c["profile_id"], "project_id": c["project_id"]})
        assert conv.status_code == 200, conv.text
        r = http.post(f"{BASE}/conversations/{conv.json()['id']}/messages", headers=h,
                      json={"text": "Research the European heat pump market for 2026, with sources."})
        assert r.status_code == 200, r.text
        rid = r.json()["run_id"]
        ap = _wait(lambda: http.get(f"{BASE}/runs/{rid}").json()["approvals"], 120, "the terminal check's approval")[0]
        assert ap["tool"] == "run_command"
        assert http.post(f"{BASE}/tool_calls/{ap['id']}/decision", headers=h, json={"decision": "approve"}).status_code == 200
        run = _wait(lambda: (lambda v: v if v["status"] in ("succeeded", "failed", "cancelled", "partial_success") else None)(
            http.get(f"{BASE}/runs/{rid}").json()), 120, "the run to finish")
        assert run["status"] == "succeeded", run
        assert len([a for a in run["agents"] if a.get("parent_agent_id")]) == 3
        srcs = http.get(f"{BASE}/projects/{c['project_id']}/sources").json()
        assert len(srcs) == 3 and all(s["url"].startswith("https://") and s["retrieved_at"] for s in srcs)
        arts = http.get(f"{BASE}/projects/{c['project_id']}/artifacts").json()
        assert len(arts) == 1 and arts[0]["kind"] == "report"
        msg = http.get(f"{BASE}/conversations/{conv.json()['id']}/messages").json()[-1]
        assert msg["role"] == "assistant" and sorted(x["n"] for x in msg["citations"]) == [1, 2, 3]
        assert http.get(f"{BASE}/projects/{c['project_id']}/runs").json()["runs"][0]["id"] == rid
        http.close()
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
    while not lines.empty():
        out.append(lines.get_nowait())
    printed = "".join(out)
    assert c["password"] not in printed
    assert proc.returncode in (0, -signal.SIGTERM), (proc.returncode, printed[-2000:])
