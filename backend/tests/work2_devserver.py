"""A REAL-backend dev server for the Work web end-to-end tests (test code: it lives under tests/ and is not packaged).

It runs the real Semechka app (uvicorn, lifespan on, so the Work supervisor and every real module run) on a fresh data
directory, with the two external services replaced by the same doubles the integration tests use:
  * the Spark's llama.cpp router -> tests/fake_work2_router.py in scripted mode (tests/work2_script.py decides each agent turn);
  * the Aurora workhost          -> tests/fake_workhost.py (real TLS + HMAC), reached by a real execution.WorkhostClient that is
    injected through st.__dict__["work2_exec"] / ["work2_research"] (semechka/work/deps2.py), never through settings or env.

Seeded: an owner account (platform owner, so it holds mode.work), its organisation, Work switched on (modes.work.enabled,
work2.enabled, work2.max_mode = full), one llama.cpp backend pointing at the fake router with two work-ready models, and a
profile "Market research" (Ask mode) with a project "Heat pumps". Any message without a [[tag]] starts the scripted research
run: the lead writes a plan of three research tasks (three subagents that run at the same time), each searches, reads a page and
records a verified finding; the lead lists the sources, compiles a cited report, publishes it as an artifact, runs a terminal
check (`run_command`, which waits for approval in Ask mode) and answers with [n] citations. "[[research]]" runs the same with
two subagents started by spawn_agent instead of a plan.

Usage (from backend/, on Aurora: never on the workstation):
    PYTHONPATH=. python -m tests.work2_devserver --port 8931 --data /mnt/storage/.../devdata [--web-dir ../web/build]
        [--host 127.0.0.1] [--speed 1.0]
It prints `PORT <n>` and `CREDENTIALS <path>` (a 0600 JSON file: url, email, password, profile and project ids). The password
is never printed. SIGINT / SIGTERM stops it (the app drains the supervisor first).
"""
from __future__ import annotations

import argparse
import secrets
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn

from . import fake_work2_router as fr
from . import fake_workhost as fwh
from . import work2_env as env
from . import work2_script as ws
from .conftest import Api

EMAIL = "owner@work2.test"


def _serve_thread(app, port: int, name: str) -> uvicorn.Server:
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=srv.run, daemon=True, name=name).start()
    for _ in range(200):
        if srv.started:
            return srv
        time.sleep(0.05)
    raise RuntimeError(f"{name} did not start")


def build(port: int, data: Path, *, host: str = "127.0.0.1", web_dir: Path | None = None, speed: float = 1.0):
    """Start the doubles, create and seed the real app. -> (app, credentials dict, [servers to stop])."""
    from semechka.app import create_app
    from semechka.config import Config

    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    side = data / "doubles"
    side.mkdir(exist_ok=True, mode=0o700)

    # the scripted router
    fr.reset(loaded=env.MODELS)
    script = ws.Script(delay=max(0.0, 0.4 * speed))
    script.on("", ws.research_lead_planned)
    fr.SCRIPT["fn"] = script
    rport = fwh.free_port()
    router = _serve_thread(fr.app, rport, "fake-router")
    router_url = f"http://127.0.0.1:{rport}/v1"

    # the workhost (TLS, HMAC key file 0600 under data/doubles)
    wh = fwh.serve(side)
    ws.install_pages(wh.fake)
    wh.fake.delay.update({"search": 0.3 * speed, "fetch": 0.4 * speed})

    # the real app on a fresh data directory, seeded through its own API (the lifespan starts with uvicorn below)
    cfg = Config(data_dir=data, host=host, port=port, web_dir=web_dir)
    cfg.background = True
    app = create_app(cfg)
    st = app.state.sem
    api = Api(app)
    password = secrets.token_urlsafe(18)
    env.complete_setup(api, st, router_url, fr.KEY, env.write_spark_llm(side / "spark-llm"), email=EMAIL, password=password,
                       name="Dev Owner")
    env.enable_work(api)
    env.attach_workhost(st, wh, instance="devserver")
    p = api.post("/api/work/v2/profiles", json={"name": "Market research", "permission_mode": "ask",
                                                "instructions": "Cite every factual claim with its source number.",
                                                "research_prefs": {"depth": "standard"}})
    assert p.status_code == 200, p.text
    prj = api.post(f"/api/work/v2/profiles/{p.json()['id']}/projects",
                   json={"name": "Heat pumps", "brief": "Size up the European heat pump market for a 2027 launch."})
    assert prj.status_code == 200, prj.text
    creds = {"url": f"http://{host}:{port}", "email": EMAIL, "password": password, "profile_id": p.json()["id"],
             "project_id": prj.json()["id"], "router_url": router_url, "workhost_url": wh.url, "data_dir": str(data),
             "note": "Test credentials of a throwaway dev server (tests/work2_devserver.py)."}
    return app, creds, [router, wh]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--data", type=Path, default=None, help="data directory (default: a new temporary directory)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--web-dir", type=Path, default=None, help="a web build (web/build) to serve at /")
    ap.add_argument("--speed", type=float, default=1.0, help="scales the scripted model's and the host's latency (0 = instant)")
    a = ap.parse_args(argv)
    data = a.data or Path(tempfile.mkdtemp(prefix="work2-devserver-"))
    app, creds, doubles = build(a.port, data, host=a.host, web_dir=a.web_dir, speed=a.speed)
    cred_path = data / "devserver-credentials.json"
    env.write_private(cred_path, creds)
    server = uvicorn.Server(uvicorn.Config(app, host=a.host, port=a.port, log_level="warning"))
    # uvicorn runs in a thread (so the port is announced only once it is listening); this thread turns SIGINT / SIGTERM into
    # a graceful shutdown (lifespan end: the Work supervisor drains, container jobs keep running on the fake host).
    stop = lambda *_a: setattr(server, "should_exit", True)  # noqa: E731
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    t = threading.Thread(target=server.run, name="semechka", daemon=True)
    t.start()
    try:
        while not server.started:
            if not t.is_alive():
                print("FAILED the server did not start", flush=True)
                return 1
            time.sleep(0.05)
        print(f"PORT {a.port}", flush=True)
        print(f"CREDENTIALS {cred_path}", flush=True)
        while t.is_alive():
            t.join(0.5)
    finally:
        for d in doubles:
            try:
                d.stop() if callable(getattr(d, "stop", None)) else setattr(d, "should_exit", True)
            except Exception:  # noqa: BLE001 - daemon threads end with the process anyway
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
