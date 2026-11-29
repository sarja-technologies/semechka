#!/usr/bin/env python3
"""Set up a THROWAWAY Semechka instance for the Work 0.22.0 live acceptance run (run ON the Spark). Never point it at Salted,
Roasted or staging: every step refuses a data directory or base URL of those instances.

Three steps, in this order:

  wizard    (stdlib, over HTTP, the instance running): the first-run wizard (owner account with a generated password), the
            llama.cpp router backend with the Work models enabled, Work switched on and pointed at the execution host, and a
            second throwaway person (Work access, ordinary member) for the cross-person checks.
                python3 -I work2_live_setup.py wizard --base http://127.0.0.1:8796 --data ~/semechka-deploy/w2live/data \
                    --creds ~/semechka-deploy/w2live/creds.json --router-key-file ~/spark-llm/work.key \
                    --models qwen3.6-35b-a3b,gemma-4-26b-a4b,qwen3-4b-instruct-2507,qwen3.8-27b-agent \
                    --exec-url https://192.168.20.98:8871 --exec-ca ~/semechka-deploy/secrets/workhost/ca.pem \
                    --exec-key ~/semechka-deploy/secrets/workhost/hmac.key --instance w2live
  operator  (the instance's venv python, the instance STOPPED): backend options the admin API does not expose
            (spark_llm_dir, so the registry reads models.ini/models.verified.json) and the model probe import.
                <venv>/bin/python -I work2_live_setup.py operator --data ... --spark-llm-dir ~/spark-llm --probes model-probes.json
  check     (stdlib, over HTTP): /api/work/v2/status and /models as the owner (what Work sees).

Secrets: the setup token, the router key and the generated passwords are read from / written to files only (0600); nothing
secret is printed, logged or passed as an argument.
"""
from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import pathlib
import secrets
import sys
import urllib.error
import urllib.request

REFUSED = ("salted", "roasted", "staging")
REFUSED_PORTS = (":8787", ":8788", ":8790")


def _guard(data: pathlib.Path | None, base: str | None) -> None:
    if data is not None and any(part in REFUSED for part in data.expanduser().resolve().parts):
        sys.exit(f"refusing: {data} belongs to a production or staging instance")
    if base and any(base.rstrip("/").endswith(p) for p in REFUSED_PORTS):
        sys.exit(f"refusing: {base} is a production or staging port")


def write_private(path: pathlib.Path, data: dict) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    os.chmod(path, 0o600)


class Api:
    """A signed-in browser: cookie jar, CSRF header on writes, Origin = base."""

    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.csrf = ""

    def call(self, method: str, path: str, body=None, headers: dict | None = None, timeout: float = 120.0):
        h = {"Content-Type": "application/json", "Origin": self.base, **(headers or {})}
        if method != "GET" and self.csrf:
            h["x-csrf-token"] = self.csrf
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path, method=method, data=data, headers=h)
        try:
            with self.op.open(r, timeout=timeout) as x:
                raw = x.read()
                return x.status, (json.loads(raw) if raw and raw[:1] in b"{[" else raw)
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, raw[:300]

    def ok(self, method: str, path: str, body=None, **kw):
        code, out = self.call(method, path, body, **kw)
        if code >= 300:
            raise SystemExit(f"{method} {path} -> {code} {str(out)[:300]}")
        return out

    def login(self, email: str, password: str) -> None:
        self.ok("POST", "/api/auth/login", {"email": email, "password": password})
        self.csrf = self.ok("GET", "/api/me")["csrf"]


def wizard(a) -> int:
    data = pathlib.Path(a.data).expanduser()
    _guard(data, a.base)
    creds_path = pathlib.Path(a.creds).expanduser()
    api = Api(a.base)
    st = api.ok("GET", "/api/setup/status")
    if not st.get("needs_setup"):
        sys.exit("setup is already complete on this instance (use a fresh data directory)")
    token = (data / "setup-token").read_text().strip()
    router_key = pathlib.Path(a.router_key_file).expanduser().read_text().strip()
    models = [m.strip() for m in a.models.split(",") if m.strip()]
    owner = {"email": f"owner@{a.domain}", "password": secrets.token_urlsafe(18), "display_name": "W2 Live Owner"}
    out = api.ok("POST", "/api/setup/complete", {
        "owner": owner, "preset": "business",
        "settings": {"privacy.chat_retention_days": 30, "auth.mfa_policy": "optional"},
        "backend": {"adapter": "llamacpp", "base_url": a.router_url, "api_key": router_key},
        "backend_name": "Spark LLM router", "enable_models": models}, headers={"x-setup-token": token}, timeout=300)
    del router_key, token
    print("setup:", {k: v for k, v in out.items() if k in ("ok", "models_enabled", "backend_error")})
    creds = {"base": a.base, "owner": {"email": owner["email"], "password": owner["password"]},
             "note": "Throwaway credentials of the w2live test instance; delete with the instance."}
    write_private(creds_path, creds)
    api.csrf = api.ok("GET", "/api/me")["csrf"]
    settings = {"modes.work.enabled": True, "work2.enabled": True, "work2.max_mode": "full",
                "work2.exec_backend": "aurora", "work2.exec_url": a.exec_url,
                "work2.exec_ca_file": str(pathlib.Path(a.exec_ca).expanduser()),
                "work2.exec_key_file": str(pathlib.Path(a.exec_key).expanduser()), "work2.instance": a.instance}
    for k, v in settings.items():
        api.ok("PUT", f"/api/admin/settings/{k}", {"value": v, "confirm_weaker": True})
        print(f"set {k} = {v!r}")
    # the second throwaway person: an ordinary member with Work access only (per-person override), same organisation
    b = {"email": f"person-b@{a.domain}", "password": secrets.token_urlsafe(18)}
    uid = api.ok("POST", "/api/admin/users", {"email": b["email"], "display_name": "W2 Live Person B",
                                               "password": b["password"], "role_id": "member"})["id"]
    api.ok("PUT", f"/api/admin/users/{uid}/override", {"grants": ["mode.work"], "denies": []})
    creds["b"] = {**b, "id": uid}
    write_private(creds_path, creds)
    print("person B created (Work access by override); credentials in", creds_path)
    return 0


def operator(a) -> int:
    data = pathlib.Path(a.data).expanduser()
    _guard(data, None)
    from sqlalchemy import select

    from semechka.config import Config
    from semechka.models import Backend
    from semechka.state import AppState
    from semechka.work import modelcaps
    cfg = Config(data_dir=data)
    cfg.background = False
    st = AppState.build(cfg)
    with st.db.session(write=True) as s:
        for b in s.execute(select(Backend).where(Backend.adapter == "llamacpp")).scalars():
            b.options = {**(b.options or {}), "spark_llm_dir": str(pathlib.Path(a.spark_llm_dir).expanduser())}
            print("backend", b.id, "options keys:", sorted(b.options))
    with st.db.session(write=True) as s:
        res = modelcaps.import_probe_results(st, s, pathlib.Path(a.probes).expanduser(), created_by="w2live-setup")
    print("probe import:", json.dumps(res))
    return 0


def check(a) -> int:
    _guard(None, a.base)
    creds = json.loads(pathlib.Path(a.creds).expanduser().read_text())
    api = Api(creds["base"])
    api.login(creds["owner"]["email"], creds["owner"]["password"])
    st = api.ok("GET", "/api/work/v2/status")
    print("status:", json.dumps({k: st.get(k) for k in ("enabled", "ready", "problems", "exec", "research", "models_ready",
                                                        "orchestrator", "tools_unavailable")}, indent=1))
    for m in api.ok("GET", "/api/work/v2/models"):
        print("model", m.get("id"), m.get("label"), m.get("family"), m.get("state"), "ctx", m.get("context"), "tools", m.get("tools"),
              "parallel", m.get("parallel"), "mem", m.get("memory_gib"), "work_ready", m.get("work_ready"),
              "limits", (m.get("limitations") or [])[:2])
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("wizard")
    w.add_argument("--base", required=True)
    w.add_argument("--data", required=True)
    w.add_argument("--creds", required=True)
    w.add_argument("--router-url", default="http://127.0.0.1:8080/v1")
    w.add_argument("--router-key-file", required=True)
    w.add_argument("--models", required=True)
    w.add_argument("--exec-url", required=True)
    w.add_argument("--exec-ca", required=True)
    w.add_argument("--exec-key", required=True)
    w.add_argument("--instance", required=True)
    w.add_argument("--domain", default="w2live.test")
    o = sub.add_parser("operator")
    o.add_argument("--data", required=True)
    o.add_argument("--spark-llm-dir", required=True)
    o.add_argument("--probes", required=True)
    c = sub.add_parser("check")
    c.add_argument("--creds", required=True)
    c.add_argument("--base", default=None)
    a = ap.parse_args()
    return {"wizard": wizard, "operator": operator, "check": check}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
