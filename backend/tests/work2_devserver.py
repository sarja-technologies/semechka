"""A REAL-backend dev server for the Work web end-to-end tests (test code: it lives under tests/ and is not packaged).

It runs the real Semechka app (uvicorn, lifespan on, so the Work supervisor and every real module run) on a fresh data
directory, with the two external services replaced by the same doubles the integration tests use:
  * the Spark's llama.cpp router -> tests/fake_work2_router.py in scripted mode (tests/work2_script.py decides each agent turn);
  * the Aurora workhost          -> tests/fake_workhost.py (real TLS + HMAC), reached by a real execution.WorkhostClient that is
    injected through st.__dict__["work2_exec"] / ["work2_research"] (semechka/work/deps2.py), never through settings or env.

Seeded: an owner account (platform owner, so it holds mode.work), its organisation, Work switched on (modes.work.enabled,
work2.enabled, work2.max_mode = ask), one llama.cpp backend pointing at the fake router with two work-ready models, and a
profile "Market research" (Ask mode) with a project "Heat pumps". Any message without a [[tag]] starts the scripted research
run: the lead writes a plan of three research tasks (three subagents that run at the same time), each searches, reads a page and
records a verified finding; the lead lists the sources, compiles a cited report, publishes it as an artifact, runs a terminal
check (`run_command`, which waits for approval in Ask mode) and answers with [n] citations. "[[research]]" runs the same with
two subagents started by spawn_agent instead of a plan.

`--script web` (the web end-to-end tests, web/playwright.work2-real.config.ts) runs tests/work2_webscript.py instead: the same
research, plus a researcher that browses (outside Ask mode), files the lead writes into the workspace, a chart artifact, findings
of every status, words streamed one by one and the lead's reasoning. It also enables two more router models (a JSON-fallback one,
measured by a real admin probe, and one that cannot call tools), a fake host whose shell knows `ls` and answers 127 for unknown
commands, and a browser screenshot that looks like a page.

Usage (from backend/, on Aurora: never on the workstation):
    PYTHONPATH=. python -m tests.work2_devserver --port 8931 --data /mnt/storage/.../devdata [--web-dir ../web/build]
        [--host 127.0.0.1] [--speed 1.0] [--script research|web]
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
from . import work2_webscript as wws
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


def build(port: int, data: Path, *, host: str = "127.0.0.1", web_dir: Path | None = None, speed: float = 1.0,
          script_name: str = "research"):
    """Start the doubles, create and seed the real app. -> (app, credentials dict, [servers to stop])."""
    from semechka.app import create_app
    from semechka.config import Config

    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    side = data / "doubles"
    side.mkdir(exist_ok=True, mode=0o700)

    # the scripted router
    web = script_name == "web"
    fr.reset(loaded=env.MODELS)
    script = ws.Script(delay=max(0.0, 0.4 * speed))
    script.on("", ws.research_lead_planned)
    if web:
        wws.install(script)
        wws.WORD_DELAY = 0.04 * max(0.0, speed)
        wws.SLOW_STEP = 1.0 * max(0.0, speed)
    rport = fwh.free_port()
    router = _serve_thread(fr.app, rport, "fake-router")
    router_url = f"http://127.0.0.1:{rport}/v1"

    # the workhost (TLS, HMAC key file 0600 under data/doubles)
    wh = fwh.serve(side, program=web_program if web else None)
    (wws if web else ws).install_pages(wh.fake)
    if web:
        _page_screenshots(wh.fake)
    wh.fake.delay.update({"search": 0.3 * speed, "fetch": 0.4 * speed})

    # the real app on a fresh data directory, seeded through its own API (the lifespan starts with uvicorn below)
    cfg = Config(data_dir=data, host=host, port=port, web_dir=web_dir)
    cfg.background = True
    app = create_app(cfg)
    st = app.state.sem
    api = Api(app)
    password = secrets.token_urlsafe(18)
    opts = env.write_spark_llm(side / "spark-llm")
    if web:
        _more_models(Path(opts["spark_llm_dir"]))
    env.complete_setup(api, st, router_url, fr.KEY, opts, email=EMAIL, password=password, name="Dev Owner")
    env.enable_work(api, max_mode="full")  # the person may choose any mode; the seeded profile starts with Ask
    if web:
        _enable_and_probe(api, st)
    fr.SCRIPT["fn"] = script   # after the probes: they talk to the router's built-in behaviour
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


# ---- the web e2e setup (--script web) ------------------------------------------------------------------------------------
EXTRA_MODELS = {"olmo-json-7b": 32768, "notools-12b": 32768}   # the fake router's JSON-fallback model, and one with no tools


def _more_models(d: Path) -> None:
    """Two more router models in the operator's files: a context window each (models.ini, models.json), nothing measured."""
    import json
    ini = (d / "models.ini").read_text()
    for m, ctx in EXTRA_MODELS.items():
        ini += f"\n[{m}]\nmodel = /models/{m}.gguf\nctx-size = {ctx}\nparallel = 2\n"
    # a context size of the main model: the same weights file started with one slot
    ini += "\n[qwen3.6-35b-a3b--long]\nmodel = /models/q36.gguf\nctx-size = 131072\nparallel = 1\n"
    (d / "models.ini").write_text(ini)
    rows = json.loads((d / "models.json").read_text())
    rows += [{"id": m, "ctx": ctx, "parallel": 2, "est_mem_mb": 6000} for m, ctx in EXTRA_MODELS.items()]
    (d / "models.json").write_text(json.dumps(rows))


def _enable_and_probe(api, st) -> None:
    """Offer the extra models (as the setup wizard offers its models: enabled, granted to owners and members), then measure the
    JSON-fallback one with the real admin probe (the other stays unmeasured: no tool calling, so not ready for Work)."""
    from sqlalchemy import select
    from semechka.models import Model, ModelGrant
    with st.db.session(write=True) as s:
        for m in s.execute(select(Model).where(Model.real_id.in_(list(EXTRA_MODELS)))).scalars():
            m.enabled = True
            for rid in ("owner", "member", "platform_admin"):
                s.add(ModelGrant(model_id=m.id, subject_type="role", subject_id=rid, effect="allow"))
    ids = {m["label"]: m["id"] for m in api.get("/api/work/v2/models").json()}
    if "olmo-json-7b" in ids:
        r = api.post(f"/api/work/v2/models/{ids['olmo-json-7b']}/probe?allow_load=1")
        if r.status_code != 200:
            print(f"NOTE the probe of olmo-json-7b answered {r.status_code}", flush=True)


def web_program(host, ws_id: str, shell: str | None, argv: list | None) -> tuple[list, int]:
    """The fake host's shell for the web tests: fwh.default_program, plus `ls` (the workspace's top level), `wc -w FILE`, and
    "not found" with exit code 127 for a program it does not know (a real shell's answer)."""
    line = shell if shell is not None else " ".join(argv or [])
    known = {"sleep", "echo", "seq", "cat", "exit", "python3", "python"}
    out, code, t = [], 0, 0.0
    for part in [p.strip() for p in line.split("&&") if p.strip()]:
        w = part.split()
        if w[0] == "ls":
            names = sorted({p.split("/", 1)[0] + ("/" if "/" in p else "") for (wsx, p) in host.files if wsx == ws_id})
            out.append((t, "stdout", "".join(n + "\n" for n in names)))
        elif w[0] == "wc" and len(w) > 2:
            data = host.files.get((ws_id, w[-1].removeprefix("/work/")))
            if data is None:
                out.append((t, "stderr", f"wc: {w[-1]}: No such file or directory\n"))
                code = 1
                break
            out.append((t, "stdout", f"{len(data.split())} {w[-1]}\n"))
        elif w[0] in known:
            o, c = fwh.default_program(host, ws_id, part, None)
            out += [(t + at, st_, tx) for (at, st_, tx) in o]
            t = max([t] + [t + at for (at, _s, _x) in o])
            if c:
                code = c
                break
        else:
            out.append((t, "stderr", f"sh: 1: {w[0]}: not found\n"))
            code = 127
            break
    return out, code


def _page_png(url: str, title: str) -> str:
    """A screenshot-like PNG of a page (address bar, title, text lines, a table), base64. Pillow draws it; without Pillow the
    fake host's 1x1 PNG stays."""
    import base64
    import io
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return fwh.PNG_1PX
    w, h = 1280, 800
    im = Image.new("RGB", (w, h), (255, 255, 255))
    d = ImageDraw.Draw(im)

    def font(size):
        for f in ("DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "LiberationSans-Regular.ttf"):
            try:
                return ImageFont.truetype(f, size)
            except OSError:
                continue
        return ImageFont.load_default()
    d.rectangle([0, 0, w, 64], fill=(28, 58, 94))
    d.text((40, 20), url.split("/")[2], fill=(255, 255, 255), font=font(22))
    d.text((40, 100), title, fill=(20, 20, 20), font=font(34))
    y = 170
    for i in range(6):
        d.rectangle([40, y, 40 + (1100 if i % 3 else 820), y + 12], fill=(214, 218, 224))
        y += 30
    d.text((40, y + 20), "Subsidy table", fill=(28, 58, 94), font=font(24))
    y += 70
    for r, (a, b) in enumerate((("Member state", "2027 budget"), ("Germany", "-22 %"), ("France", "-18 %"), ("Italy", "-20 %"))):
        d.rectangle([40, y, 760, y + 40], outline=(200, 204, 210), fill=(242, 244, 247) if r == 0 else (255, 255, 255))
        d.text((56, y + 9), a, fill=(30, 30, 30), font=font(18))
        d.text((420, y + 9), b, fill=(30, 30, 30), font=font(18))
        y += 40
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode()


def _page_screenshots(fake) -> None:
    """The fake host's browser answers a screenshot with a picture of the page it is on (instead of its 1x1 PNG)."""
    import json
    original = fake._browser

    def browser(s: dict, j: dict):
        r = original(s, j)
        if j.get("action") != "screenshot" or r.status_code != 200:
            return r
        body = json.loads(r.body)
        body["screenshot_b64"] = _page_png(s["url"] if s["url"].startswith("http") else "https://about.blank/",
                                           s["title"] or s["url"])
        return fwh.JSONResponse(body)
    fake._browser = browser


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--data", type=Path, default=None, help="data directory (default: a new temporary directory)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--web-dir", type=Path, default=None, help="a web build (web/build) to serve at /")
    ap.add_argument("--speed", type=float, default=1.0, help="scales the scripted model's and the host's latency (0 = instant)")
    ap.add_argument("--script", choices=("research", "web"), default="research",
                    help="the scripted run: research (tests/work2_script.py) or web (tests/work2_webscript.py, web e2e)")
    a = ap.parse_args(argv)
    data = a.data or Path(tempfile.mkdtemp(prefix="work2-devserver-"))
    app, creds, doubles = build(a.port, data, host=a.host, web_dir=a.web_dir, speed=a.speed, script_name=a.script)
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
