"""A REAL-module Work 0.22.0 install for tests/test_work2_integration.py and tests/work2_devserver.py (test code, not packaged).

Only external services are doubles: the Spark's llama.cpp router (tests/fake_work2_router.py, in scripted mode) and the Aurora
workhost (tests/fake_workhost.py, real TLS + HMAC). Semechka itself is the real app: the real model registry (modelcaps) and
client (llm) talk to the fake router through a real `llamacpp` backend row; profiles, context, memory, the engine, the research
tools and execution.WorkhostClient are the real modules. The one injection is the workhost CLIENT (a real WorkhostClient pointed
at the fake host) through st.__dict__["work2_exec"] / ["work2_research"] (semechka/work/deps2.py), never settings or env.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from sqlalchemy import select

# The router's models.ini as the operator keeps it (ctx-size / parallel = the per-request window modelcaps reports).
INI = """version = 1

[*]
ctx-size = 32768
parallel = 2

[qwen3.6-35b-a3b]
model = /models/q36.gguf
ctx-size = 131072
parallel = 2

[qwen3-4b-instruct-2507]
model = /models/q4b.gguf
ctx-size = 65536
parallel = 2
"""
VERIFIED = {"measured": "integration fixture", "models": {
    "qwen3.6-35b-a3b": {"tool_roundtrip": True, "context_retention": True, "coding_agent_compatible": True,
                        "loaded_memory_mib": 30 * 1024},
    "qwen3-4b-instruct-2507": {"tool_roundtrip": True, "context_retention": True, "loaded_memory_mib": 8 * 1024},
}}
MODELS_JSON = [{"id": "qwen3.6-35b-a3b", "ctx": 131072, "parallel": 2, "reasoning": True, "est_mem_mb": 31000},
               {"id": "qwen3-4b-instruct-2507", "ctx": 65536, "parallel": 2, "est_mem_mb": 8000}]
MODELS = ("qwen3.6-35b-a3b", "qwen3-4b-instruct-2507")


def write_spark_llm(d: Path) -> dict:
    """The operator's spark-llm directory (models.ini, models.json, models.verified.json) and a /proc/meminfo stand-in with room
    to spare. -> the backend options that point the real adapter and registry at them."""
    d.mkdir(parents=True, exist_ok=True)
    (d / "models.ini").write_text(INI)
    (d / "models.json").write_text(json.dumps(MODELS_JSON))
    (d / "models.verified.json").write_text(json.dumps(VERIFIED))
    mem = d / "meminfo"
    mem.write_text(f"MemTotal:       {121 * 1024 * 1024} kB\nMemFree:        1 kB\nMemAvailable:   {100 * 1024 * 1024} kB\n")
    return {"spark_llm_dir": str(d), "meminfo_path": str(mem)}


def complete_setup(api, st, router_url: str, router_key: str, options: dict, *, email: str, password: str,
                   name: str = "Olga Owner") -> None:
    """The first-run wizard through its real API: an owner, an organisation and ONE llama.cpp backend (the fake router) with
    MODELS enabled; then the backend options above."""
    from semechka.models import Backend
    from semechka.routers.setup import ensure_setup_token
    r = api.post("/api/setup/complete", headers={"x-setup-token": ensure_setup_token(st)}, json={
        "owner": {"email": email, "password": password, "display_name": name}, "preset": "business",
        "settings": {"privacy.chat_retention_days": 30, "auth.mfa_policy": "optional"},
        "backend": {"adapter": "llamacpp", "base_url": router_url, "api_key": router_key},
        "enable_models": list(MODELS)})
    assert r.status_code == 200, r.text
    api.csrf = api.get("/api/me").json()["csrf"]
    with st.db.session(write=True) as s:
        for b in s.execute(select(Backend)).scalars():
            b.options = {**(b.options or {}), **options}


def enable_work(api, *, max_mode: str = "full") -> None:
    for k, v in (("modes.work.enabled", True), ("work2.enabled", True), ("work2.max_mode", max_mode)):
        r = api.put(f"/api/admin/settings/{k}", json={"value": v, "confirm_weaker": True})
        assert r.status_code == 200, r.text


def attach_workhost(st, host, instance: str = "itest"):
    """A REAL execution.WorkhostClient for the fake host (its pinned CA and 0600 HMAC key file), as the exec backend and the
    research client. Nothing else is injected: model client, registry, profiles, context, memory and tools are the real ones."""
    from semechka.work.execution import WorkhostClient
    for k in ("work2_model_client", "work2_modelcaps", "work2_profiles", "work2_context", "work2_memory", "work2_research_tools"):
        st.__dict__.pop(k, None)
    c = WorkhostClient(host.url, host.ca, host.keyf, instance)
    st.__dict__["work2_exec"] = c
    st.__dict__["work2_research"] = c
    return c


def write_private(path: Path, data: dict) -> None:
    """A 0600 file (created that way: never readable by others, not even for a moment)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    os.chmod(path, 0o600)
