"""Capability registry for Semechka Work (workstream "models"): which models a person may use as Work agents and what each one can
really do, with the evidence for every claim (contracts.ModelInfo / ModelCaps).

Layers, cheapest first. A later layer refines an earlier one; nothing is ever derived from a model's NAME (names only pick the
family label and the default role preference order):
  1. catalogue   Model rows (enabled / available / meta / capabilities / admin profile) under the same access rules as Chat
                 (services.accessible_models for mode "work"), narrowed by an organisation's model allow-list when one is given;
  2. runtime     the llama.cpp router (/v1/models: loaded | loading | unloaded, and the per-slot n_ctx of a running model; /props:
                 server build), a Yaob runtime's /status, an OpenAI-compatible endpoint (no load step);
  3. configured  models.ini in the router backend's `spark_llm_dir` (Semechka runs on the Spark): ctx-size and parallel, so the
                 per-request window is ctx-size / parallel even when models.json and the catalogue are stale (investigation 03 2.2);
  4. measured    models.verified.json (tool round trip, retention, coding agent), profiles.json (memory, tok/s, needle, quality)
                 and cached probe results (wk_model_probes, valid while their fingerprint matches the live configuration).

Work-only. Nothing here writes Model rows or touches Chat's catalogue sync or context fitting, so Chat cannot regress.
Listing and choosing NEVER load a model; only probe(..., allow_load=True) may, after a memory admission check
(MemAvailable >= model memory + 16 GiB) and only when the router has a free instance slot (no eviction of someone else's model).

Blocking note: list_models / get_model / choose are synchronous (they run inside request handlers and the engine's planning
step). They read the runtime state through a 5 s cache; a cache miss costs one loopback HTTP call (timeout 3 s). Async callers
should `await refresh_residency(st)` first so the synchronous call is served from the cache.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

from .. import catalog_svc, chat_svc, services
from ..adapters import AdapterError
from ..adapters import llamacpp as lc
from ..backends_svc import adapter_for
from ..models import Backend, Model
from . import proto
from .contracts import ROLES, ModelCaps, ModelInfo
from .models import WkModelProbe

PROBE_HEADROOM_GIB = 16.0      # brief + Spark policy: a probe that loads a model must leave this much free
LOAD_HEADROOM_GIB = 8.0        # the llama.cpp adapter's own admission headroom (choose() prefers models that pass it)
RESIDENCY_TTL = 5.0
DEFAULT_MIN_CONTEXT = 16384
DEFAULT_MAX_MODELS_PER_RUN = 2  # router --models-max 3 minus one slot left for interactive chat (investigation 03 7.3)
EFFORT_LABELS: dict[str, str] = {
    "minimal": "Minimal",
    "low": "Light",
    "medium": "Medium",
    "high": "High",
    "xhigh": "Extra High",
    "max": "Max",
    "off": "Off",
    "on": "On",
}

# Default preference order per role (investigation 03 section 7.2, from measured data). A POLICY, not a capability: a model is
# only taken when its measured capabilities meet the role's requirements, and a profile's explicit choice always wins.
ROLE_DEFAULTS: dict[str, tuple[str, ...]] = {
    "orchestrator": ("qwen4-35b-a3b--long", "qwen3.6-35b-a3b--long", "qwen3.6-35b-a3b", "qwen3.8-27b-agent", "qwen3.8-27b",
                     "gemma-4-26b-a4b", "qwen3-coder-next", "gpt-oss-120b"),
    "subagent": ("qwen3.6-35b-a3b", "qwen3.6-35b-a3b--long", "qwen3.6-35b-a3b--fast", "qwen3-4b-instruct-2507",
                 "gemma-4-26b-a4b", "qwen3.8-27b"),
    "research": ("qwen4-35b-a3b--max", "qwen3.6-35b-a3b--max", "qwen3.6-35b-a3b--long", "qwen3.6-35b-a3b", "gemma-4-26b-a4b--long",
                 "gemma-4-26b-a4b"),
    "coding": ("qwen3-coder-next", "qwen3-coder-next--long", "qwen3.6-35b-a3b", "qwen3.8-27b", "gpt-oss-120b"),
    "review": ("gemma-4-26b-a4b", "gemma-4-26b-a4b--long", "qwen3.6-35b-a3b", "gpt-oss-120b"),
}
NEEDS = {"tools", "native_tools", "structured", "reasoning", "vision", "parallel_tools", "coding"}

_FILE_CACHE: dict[str, tuple[float, Any]] = {}


class ProbeError(Exception):
    """A probe was refused or could not run. `code` is machine-readable, the message is safe to show."""

    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message}


# =========================================================================================================================
# Operator files on the Spark (read-only; cached by mtime; file paths never leave this module)
# =========================================================================================================================

def _cached(path: Path, parse) -> Any:
    try:
        mt = path.stat().st_mtime
    except OSError:
        return None
    hit = _FILE_CACHE.get(str(path))
    if hit and hit[0] == mt:
        return hit[1]
    try:
        data = parse(path.read_text())
    except (OSError, ValueError):
        return None
    _FILE_CACHE[str(path)] = (mt, data)
    return data


def parse_ini(text: str) -> dict[str, dict[str, str]]:
    """llama-server --models-preset file: optional top-level keys (`version = 1`), `[*]` defaults, one `[id]` section per model."""
    secs: dict[str, dict[str, str]] = {"": {}}
    cur = ""
    for line in text.splitlines():
        s = line.strip()
        if not s or s[0] in ";#":
            continue
        if s.startswith("[") and s.endswith("]"):
            cur = s[1:-1].strip()
            secs.setdefault(cur, {})
            continue
        if "=" in s:
            k, v = s.split("=", 1)
            secs[cur][k.strip()] = v.strip()
    return secs


def _int(v: Any) -> int | None:
    try:
        n = int(str(v).strip())
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def ini_table(options: dict | None = None) -> dict[str, dict]:
    """router id -> {ctx_size, parallel, vision (mmproj present), weights (hash of the model file name), rope_scaling, spec}.
    The weights hash only lets two ids be recognised as the same GGUF; the path itself is never returned."""
    o = options or {}
    path = Path(o["models_ini"]).expanduser() if o.get("models_ini") else lc.spark_llm_dir(o) / "models.ini"
    secs = _cached(path, parse_ini) or {}
    glob = secs.get("*", {})
    out: dict[str, dict] = {}
    for sec, kv in secs.items():
        if sec in ("", "*"):
            continue
        merged = {**glob, **kv}
        out[sec] = {
            "ctx_size": _int(merged.get("ctx-size")),
            "parallel": _int(merged.get("parallel")),
            "vision": "mmproj" in kv,
            "weights": hashlib.sha256((kv.get("model") or "").encode()).hexdigest()[:12] if kv.get("model") else None,
            "rope_scaling": merged.get("rope-scaling") or None,
            "spec": merged.get("spec-type") or None,
            "embeddings": str(merged.get("embeddings", "")).lower() in ("true", "1", "on"),
        }
    return out


def profiles_index(options: dict | None = None) -> dict[str, dict]:
    """router id -> measured context profile from profiles.json (generated by the operator's catalogue builder)."""
    o = options or {}
    path = Path(o["profiles_json"]).expanduser() if o.get("profiles_json") else lc.spark_llm_dir(o) / "profiles.json"
    data = _cached(path, json.loads)
    out: dict[str, dict] = {}
    if not isinstance(data, dict):
        return out
    for base, e in (data.get("models") or {}).items():
        if not isinstance(e, dict):
            continue
        for name, p in (e.get("profiles") or {}).items():
            if isinstance(p, dict) and isinstance(p.get("id"), str):
                t = p.get("tested") if isinstance(p.get("tested"), dict) else {}
                out[p["id"]] = {"base": base, "profile": name, "ctx": p.get("ctx"), "slots": p.get("slots"),
                                "window": p.get("window"), "mem_gib": p.get("mem_gib"), "mem_peak_gib": p.get("mem_peak_gib"),
                                "load_s": p.get("load_s"), "gen_tps": t.get("gen_tps"), "pp_tps": t.get("pp_tps"),
                                "ttft_ms": t.get("ttft_ms"), "max_ctx": t.get("max_ctx"), "needle_pass": t.get("needle_pass"),
                                "quality": t.get("quality"), "quality_of": t.get("quality_of"),
                                "date": t.get("date") or str(data.get("generated") or "")[:10] or None}
    return out


def verified_meta(options: dict | None = None) -> dict:
    """The `measured` note of models.verified.json (when and how), without file paths."""
    o = options or {}
    path = Path(o["verified_json"]).expanduser() if o.get("verified_json") else lc.spark_llm_dir(o) / "models.verified.json"
    data = _cached(path, json.loads)
    note = str((data or {}).get("measured") or "") if isinstance(data, dict) else ""
    return {"date": note[:10] if note[:4].isdigit() else None}


def base_id(real_id: str) -> str:
    """`qwen3.6-35b-a3b-extended--long` -> `qwen3.6-35b-a3b`: the router id of the base preset of a context profile."""
    b = real_id.split("--", 1)[0]
    return b.removesuffix("-extended")


def context_profile(real_id: str) -> str:
    """`...--long` -> "long", `...-extended--max` -> "extended-max", a base preset -> "" (the router's own naming)."""
    if "--" not in real_id:
        return ""
    head, tail = real_id.split("--", 1)
    return ("extended-" if head.endswith("-extended") else "") + tail


# =========================================================================================================================
# Runtime state (residency) with a short cache
# =========================================================================================================================

@dataclass
class Residency:
    ok: bool
    states: dict[str, str] = field(default_factory=dict)   # real_id -> loaded | loading | unloaded
    n_ctx: dict[str, int] = field(default_factory=dict)    # real_id -> window one slot of the RUNNING model has
    build: str = ""
    max_instances: int | None = None
    detail: str = ""
    at: float = 0.0
    assumed: bool = False       # not checked yet (asked inside a write transaction with nothing cached): models count as unloaded


def _cache(st) -> dict[str, Residency]:
    return st.__dict__.setdefault("work2_residency", {})


def _router_parse(models_json: Any, props_json: Any) -> Residency:
    rows = [m for m in (models_json or {}).get("data", []) if isinstance(m, dict) and isinstance(m.get("id"), str)]
    res = Residency(ok=True, at=time.monotonic())
    for m in rows:
        res.states[m["id"]] = lc._state(m)
        n = (m.get("meta") or {}).get("n_ctx") if isinstance(m.get("meta"), dict) else None
        if res.states[m["id"]] == "loaded" and _int(n):
            res.n_ctx[m["id"]] = int(n)
    if isinstance(props_json, dict):
        res.build = str(props_json.get("build_info") or "")[:80]
        res.max_instances = _int(props_json.get("max_instances"))
    return res


def _yaob_parse(status_json: Any, real_ids: list[str], unit: str | None) -> Residency:
    from ..adapters import yaob_adapter
    res = Residency(ok=True, at=time.monotonic())
    if status_json is None:
        reason = yaob_adapter._spark_control_block_reason(unit) if unit else None
        if reason:
            return Residency(ok=False, detail=f"Blocked in Spark Control: {reason}", at=time.monotonic())
        if not unit:
            return Residency(ok=False, detail="The Yaob runtime does not answer.", at=time.monotonic())
        res.detail = "Service stopped; it starts on first use."
        res.states = {r: "unloaded" for r in real_ids}
        return res
    for r in real_ids:
        comp = yaob_adapter._extract_components(status_json, r)
        res.states[r] = "loaded" if comp["ready"] else ("loading" if comp["loading"] else "unloaded")
    res.build = str(status_json.get("version") or "")[:80]
    return res


def _fetch_sync(st, b: Backend, real_ids: list[str]) -> Residency:
    ad = adapter_for(b, st)
    hdr = {"Authorization": f"Bearer {ad.api_key}"} if ad.api_key else {}
    try:
        with httpx.Client(timeout=httpx.Timeout(3.0, connect=1.5)) as c:
            if b.adapter == "llamacpp":
                r = c.get(ad.root + "/v1/models", headers=hdr)
                if r.status_code >= 400:
                    return Residency(ok=False, detail=f"The model service answered {r.status_code}.", at=time.monotonic())
                p = c.get(ad.root + "/props", headers=hdr)
                return _router_parse(r.json(), p.json() if p.status_code < 400 else None)
            r = c.get(ad.root + "/status", headers=hdr)
            return _yaob_parse(r.json() if r.status_code == 200 else None, real_ids, getattr(ad, "systemd_unit", None))
    except (httpx.HTTPError, ValueError):
        if b.adapter == "yaob":
            return _yaob_parse(None, real_ids, getattr(ad, "systemd_unit", None))
        return Residency(ok=False, detail="The model service did not answer.", at=time.monotonic())


async def _fetch_async(st, b: Backend, real_ids: list[str]) -> Residency:
    ad = adapter_for(b, st)
    hdr = {"Authorization": f"Bearer {ad.api_key}"} if ad.api_key else {}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(3.0, connect=1.5)) as c:
            if b.adapter == "llamacpp":
                r = await c.get(ad.root + "/v1/models", headers=hdr)
                if r.status_code >= 400:
                    return Residency(ok=False, detail=f"The model service answered {r.status_code}.", at=time.monotonic())
                p = await c.get(ad.root + "/props", headers=hdr)
                return _router_parse(r.json(), p.json() if p.status_code < 400 else None)
            r = await c.get(ad.root + "/status", headers=hdr)
            return _yaob_parse(r.json() if r.status_code == 200 else None, real_ids, getattr(ad, "systemd_unit", None))
    except (httpx.HTTPError, ValueError):
        if b.adapter == "yaob":
            return _yaob_parse(None, real_ids, getattr(ad, "systemd_unit", None))
        return Residency(ok=False, detail="The model service did not answer.", at=time.monotonic())


def residency(st, s, b: Backend, *, max_age: float = RESIDENCY_TTL) -> Residency | None:
    """Runtime state of one backend (llamacpp / yaob), from the cache when fresh. None for backends without a runtime state."""
    if b.adapter not in ("llamacpp", "yaob"):
        return None
    hit = _cache(st).get(b.id)
    if hit and time.monotonic() - hit.at < max_age:
        return hit
    from .journal import in_write_tx
    if in_write_tx(s):
        # Never the network while this session holds the write lock (every other writer would wait for the model service).
        # A stale state is good enough to choose a model; the async callers refresh the cache first (refresh_residency).
        return hit or Residency(ok=True, assumed=True, detail="Not checked yet.", at=time.monotonic())
    ids = [m.real_id for m in s.execute(select(Model).where(Model.backend_id == b.id)).scalars()] if b.adapter == "yaob" else []
    res = _fetch_sync(st, b, ids)
    _cache(st)[b.id] = res
    return res


async def refresh_residency(st, backend_id: str | None = None, *, max_age: float = 0.0) -> None:
    """Refresh the runtime-state cache without blocking the event loop (call before list_models/choose from async code, and
    before a write transaction that chooses a model). max_age > 0 skips backends whose cached state is younger than that."""
    def load():
        with st.db.session() as s:
            now = time.monotonic()
            out = [(b, [m.real_id for m in s.execute(select(Model).where(Model.backend_id == b.id)).scalars()])
                   for b in s.execute(select(Backend)).scalars()
                   if b.enabled and b.adapter in ("llamacpp", "yaob") and (backend_id is None or b.id == backend_id)
                   and not (max_age > 0 and (h := _cache(st).get(b.id)) is not None and now - h.at < max_age)]
            for b, _ in out:
                s.expunge(b)
            return out
    rows = await asyncio.to_thread(load)
    if not rows:
        return
    results = await asyncio.gather(*[_fetch_async(st, b, ids) for b, ids in rows])
    for (b, _), res in zip(rows, results):
        _cache(st)[b.id] = res


# =========================================================================================================================
# Probe cache
# =========================================================================================================================

def _probe_rows(s, backend_ids: set[str]) -> dict[tuple[str, str], list[WkModelProbe]]:
    out: dict[tuple[str, str], list[WkModelProbe]] = {}
    if not backend_ids:
        return out
    q = select(WkModelProbe).where(WkModelProbe.backend_id.in_(backend_ids)).order_by(WkModelProbe.probed_at.desc())
    for r in s.execute(q).scalars():
        out.setdefault((r.backend_id, r.real_id), []).append(r)
    return out


def _config_of(b: Backend, m: Model, ini: dict, res: Residency | None) -> tuple[int, int, str]:
    """(ctx_size, parallel, build) that a probe fingerprint is computed from, per backend kind."""
    meta = m.meta or {}
    if b.adapter == "llamacpp":
        e = ini.get(m.real_id) or {}
        return int(e.get("ctx_size") or 0), int(e.get("parallel") or 0), (res.build if res else "")
    if b.adapter == "yaob":
        return int(meta.get("context") or 0), 1, str(meta.get("yaob_version") or (res.build if res else "") or "")
    return int(meta.get("context") or 0), 0, b.base_url


def _pick_probe(rows: list[WkModelProbe], ctx: int, par: int, build: str) -> tuple[WkModelProbe | None, WkModelProbe | None]:
    """(fresh, stale): the newest row matching the live configuration, else the newest row at all. A row whose battery could
    not reach the model ("error") is never used for claims."""
    usable = [r for r in rows if r.verdict not in ("error", "")]
    for r in usable:
        if r.fingerprint == proto.fingerprint(r.real_id, ctx, par, build):
            return r, None
        if not build and r.fingerprint == proto.fingerprint(r.real_id, ctx, par, r.build):
            return r, None  # build unknown right now (router /props unanswered): same window and slots, accept
    return None, (usable[0] if usable else None)


def _date(ts: float | None) -> str | None:
    return time.strftime("%Y-%m-%d", time.localtime(ts)) if ts else None


# =========================================================================================================================
# Building one ModelInfo
# =========================================================================================================================

FAMILY = {"qwen": "Qwen", "google": "Gemma", "meta": "Llama", "mistral": "Mistral", "yaob": "Yaob", "deepseek": "DeepSeek",
          "nous": "Hermes", "dolphin": "Dolphin", "microsoft": "Phi", "nvidia": "Nemotron", "ibm": "Granite", "glm": "GLM",
          "cohere": "Command", "allenai": "OLMo", "moonshot": "Kimi", "minimax": "MiniMax", "anthropic": "Claude",
          "gemini": "Gemini", "trinodal": "Trinodal"}


def family_of(m: Model) -> str:
    """A label for grouping (never a capability): admin profile family, else the developer recognised from the identifiers."""
    prof = m.profile or {}
    if prof.get("family"):
        return str(prof["family"])[:40]
    p = catalog_svc.detect_provider(m.real_id, m.alias, base=True) or catalog_svc.detect_provider(m.real_id, m.alias)
    if p is None:
        return "Other"
    if p.id == "openai":
        return "gpt-oss" if "oss" in (m.real_id or "").lower() else "OpenAI"
    return FAMILY.get(p.id, p.label.split(" (")[0])


def _clean_efforts(raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    for item in raw:
        s = str(item).strip().lower()
        if s in lc.EFFORTS and s not in out:
            out.append(s)
    return out


def _declared_effort_levels(m: Model, b: Backend, e_json: dict, v: dict, fs: dict) -> list[str]:
    prof = m.profile or {}
    meta = m.meta or {}
    opts = b.options or {}
    opt_efforts = opts.get("effort_levels")
    if isinstance(opt_efforts, dict):
        opt_efforts = opt_efforts.get(m.real_id) or opt_efforts.get(m.id)
    for raw in (fs.get("effort_levels"), v.get("effort_levels"), e_json.get("effort_levels"),
                prof.get("effort_levels"), meta.get("effort_levels"), opt_efforts):
        cleaned = _clean_efforts(raw)
        if cleaned:
            return cleaned
    return []


def _reasoning_meta_values(levels: list[str], reasoning: bool, ev_reasoning: dict[str, Any],
                           configured_default: Any = None) -> tuple[str, str | None, dict[str, str]]:
    if not levels:
        return "none", None, dict(EFFORT_LABELS)
    if set(levels) <= {"on", "off"}:
        if ev_reasoning.get("source") == "probe":
            default = "on" if reasoning else "off"
        else:
            default = "on" if reasoning else None
        return "toggle", default, dict(EFFORT_LABELS)
    cfg = str(configured_default).strip().lower() if configured_default is not None else ""
    if cfg in levels:
        default = cfg
    elif "medium" in levels:
        default = "medium"
    else:
        default = levels[0]
    return "effort", default, dict(EFFORT_LABELS)


def reasoning_descriptor(item: ModelInfo | ModelCaps) -> dict[str, Any]:
    """Canonical reasoning descriptor for a ModelInfo or ModelCaps instance."""
    caps = item.caps if isinstance(item, ModelInfo) else item
    levels = list(caps.reasoning_levels or [])
    mode = getattr(caps, "reasoning_mode", None)
    default = getattr(caps, "reasoning_default", None)
    labels = getattr(caps, "effort_labels", None)
    if mode not in ("none", "toggle", "effort"):
        ev_r = (caps.evidence or {}).get("reasoning") or {}
        mode, default, labels = _reasoning_meta_values(levels, bool(caps.reasoning), ev_r)
    return {
        "reasoning_mode": mode,
        "reasoning_levels": levels,
        "reasoning_default": default,
        "effort_labels": dict(labels or EFFORT_LABELS),
    }


reasoning_meta = reasoning_descriptor


def _info(st, s, m: Model, b: Backend, *, res: Residency | None, probes: dict, min_ctx: int, restricted: bool = False,
          external: bool = False) -> ModelInfo:
    o = b.options or {}
    meta = m.meta or {}
    kind = b.adapter
    lim: list[str] = []
    ev: dict[str, Any] = {}
    ini = ini_table(o) if kind == "llamacpp" else {}
    table = lc.models_table(o) if kind == "llamacpp" else {}
    verified = lc.verified_table(o) if kind == "llamacpp" else {}
    prof_ix = profiles_index(o) if kind == "llamacpp" else {}
    e_ini, e_json, v, pf = ini.get(m.real_id) or {}, table.get(m.real_id) or {}, verified.get(m.real_id) or {}, prof_ix.get(m.real_id) or {}
    vdate = verified_meta(o).get("date") if kind == "llamacpp" else None

    # ---- state ---------------------------------------------------------------------------------------------------------
    if not m.available or not b.enabled:
        state = "unavailable"
        lim.append("The model service no longer lists this model." if not m.available else "Its backend is switched off.")
    elif kind in ("llamacpp", "yaob"):
        if res is None or not res.ok:
            state = "unavailable"
            lim.append((res.detail if res else "") or "The model service did not answer.")
        elif res.assumed:
            state = "unloaded"
            ev["state"] = {"source": "not checked", "detail": res.detail}
        elif m.real_id not in res.states:
            state = "unavailable"
            lim.append("The model service does not list this model right now.")
        else:
            state = res.states[m.real_id]
            if kind == "yaob" and state == "unloaded" and res.detail:
                ev["state"] = {"source": "yaob status", "detail": res.detail}
    elif kind == "openai_compat":
        state = "loaded"
        ev["state"] = {"source": "endpoint", "detail": "Remote OpenAI-compatible endpoint: no load step."}
    else:
        state = "loaded" if meta.get("loaded") else "unloaded"

    # ---- context and slots ------------------------------------------------------------------------------------------------
    parallel, par_src = None, ""
    for val, src in ((e_ini.get("parallel"), "models.ini"), (pf.get("slots"), "profiles.json"),
                     (e_json.get("parallel"), "models.json"), (meta.get("parallel"), "catalogue")):
        if _int(val):
            parallel, par_src = int(val), src
            break
    if parallel is None:
        parallel, par_src = 1, "assumed (not reported)"
    ctx, ctx_src = None, ""
    if res is not None and res.n_ctx.get(m.real_id):
        ctx, ctx_src = res.n_ctx[m.real_id], "router (running model)"
    elif e_ini.get("ctx_size"):
        ctx, ctx_src = e_ini["ctx_size"] // max(1, e_ini.get("parallel") or 1), "models.ini ctx-size / parallel"
    elif _int(pf.get("window")):
        ctx, ctx_src = int(pf["window"]), "profiles.json"
    elif _int(e_json.get("ctx")):
        ctx, ctx_src = int(e_json["ctx"]) // max(1, _int(e_json.get("parallel")) or 1), "models.json (may be stale)"
    elif _int(meta.get("slot_ctx")):
        ctx, ctx_src = int(meta["slot_ctx"]), "catalogue (last sync)"
    elif _int(meta.get("context")):
        ctx, ctx_src = int(meta["context"]), "catalogue (backend report)"
    narrowed = []
    if _int((m.defaults or {}).get("ctx")) and (not ctx or int(m.defaults["ctx"]) < ctx):
        ctx = int(m.defaults["ctx"])
        narrowed.append("administrator's context setting")
    learned = (chat_svc.learned(st).get(m.id) or {}).get("n_ctx")
    if _int(learned) and (not ctx or int(learned) < ctx):
        ctx = int(learned)
        narrowed.append("learned from an engine refusal")
    ctx = int(ctx or 0)
    ev["context"] = {"tokens": ctx, "source": ctx_src or "unknown", "parallel": parallel, "parallel_source": par_src}
    if narrowed:
        ev["context"]["narrowed_by"] = narrowed
    if e_ini.get("ctx_size"):
        ev["context"]["ctx_size"] = e_ini["ctx_size"]
    if e_json.get("ctx") and e_ini.get("ctx_size") and (int(e_json["ctx"]) // max(1, _int(e_json.get("parallel")) or 1)) != ctx \
            and ctx_src.startswith("models.ini"):
        ev["context"]["drift"] = "models.json describes another window; models.ini (what the router runs) is used"

    # ---- memory ----------------------------------------------------------------------------------------------------------
    mem_gib, mem_src = None, ""
    if isinstance(pf.get("mem_gib"), (int, float)):
        mem_gib, mem_src = float(pf["mem_gib"]), f"profiles.json (measured {pf.get('date') or ''})".replace(" )", ")")
    elif isinstance(v.get("loaded_memory_mib"), (int, float)) and v["loaded_memory_mib"] > 0:
        mem_gib, mem_src = round(v["loaded_memory_mib"] / 1024, 2), "models.verified.json (measured at an older window)"
    elif isinstance(e_json.get("est_mem_mb"), (int, float)) and e_json["est_mem_mb"] > 0:
        mem_gib, mem_src = round(e_json["est_mem_mb"] * 0.954 / 1024, 2), "models.json (estimate)"
    elif kind == "yaob":
        need = _int(o.get("mem_need_mib")) or 8192
        mem_gib, mem_src = round(need / 1024, 2), "backend option (estimate)"
    if mem_gib is not None:
        ev["memory"] = {"gib": mem_gib, "source": mem_src}
        if isinstance(pf.get("mem_peak_gib"), (int, float)):
            ev["memory"]["peak_gib"] = pf["mem_peak_gib"]
        if mem_gib >= 80:
            lim.append(f"Needs about {mem_gib:.0f} GiB: it leaves little memory for anything else on the Spark.")

    # ---- probes ------------------------------------------------------------------------------------------------------------
    c_ctx, c_par, c_build = _config_of(b, m, ini, res)
    fresh, stale = _pick_probe(probes.get((b.id, m.real_id), []), c_ctx, c_par, c_build)
    fs = (fresh.results or {}).get("summary", {}) if fresh else {}
    ss = (stale.results or {}).get("summary", {}) if stale else {}
    if fresh:
        ev["probe"] = {"date": _date(fresh.probed_at), "verdict": fresh.verdict, "source": fresh.source, "fresh": True}
    elif stale:
        ev["probe"] = {"date": _date(stale.probed_at), "verdict": stale.verdict, "source": stale.source, "fresh": False,
                       "detail": "measured on another configuration (window, slots or server build changed)"}

    # ---- tools -------------------------------------------------------------------------------------------------------------
    admin_caps = (m.profile or {}).get("capabilities")
    inherited = None
    # Router presets started from the same weights file (a context profile, "-agent"): its base first, then the others.
    twins: list[str] = []
    if kind == "llamacpp" and e_ini.get("weights"):
        twins = sorted((rid for rid, e in ini.items() if rid != m.real_id and e.get("weights") == e_ini["weights"]),
                       key=lambda rid: (rid != base_id(m.real_id), rid))
    if not v:
        inherited = next((rid for rid in twins if verified.get(rid)), None)
        v = verified[inherited] if inherited else v
    tools, tsrc = "none", {}
    if isinstance(admin_caps, list) and admin_caps and "tools" not in admin_caps:
        # The administrator's explicit capability list replaces the reported one (catalog_svc.capabilities): no "tools" in it
        # means no tools for Work either, whatever was measured.
        tools, tsrc = "none", {"source": "admin", "detail": "An administrator's capability list for this model omits tool use."}
        lim.append("An administrator turned tool use off for this model.")
    elif fresh and fs.get("tools") in ("native", "json", "none"):
        tools, tsrc = fs["tools"], {"source": "probe", "date": _date(fresh.probed_at)}
    elif v.get("tool_roundtrip") is True:
        tools = "native"
        tsrc = {"source": "models.verified.json", "date": vdate, "detail": "one-tool round trip measured"}
        if inherited:
            tsrc["inherited_from"] = inherited
            lim.append(f"Tool use was measured on {inherited} (same weights), not on this preset.")
    elif v.get("tool_roundtrip") is False and not (stale and ss.get("tools") in ("native", "json")):
        tools, tsrc = "none", {"source": "models.verified.json", "date": vdate, "detail": "measured: never emitted a tool call"}
        lim.append("Did not call tools in the measured check.")
    elif stale and ss.get("tools") in ("native", "json"):
        tools, tsrc = ss["tools"], {"source": "probe (stale)", "date": _date(stale.probed_at)}
        lim.append("Tool use was measured on an older configuration of this model.")
    if tools == "none" and not tsrc:
        tsrc = {"source": "none", "detail": "tool use has not been measured"}
        lim.append("Tool use has not been measured on this model; an administrator can run a probe.")
    if kind == "yaob" and tools == "native":  # truthful: the Yaob adapter does not forward tools at all
        tools = "json" if (fs or ss).get("json_action") else "none"
    if kind == "yaob":
        lim.append("No native tool calling (the Yaob adapter does not forward tools); Work uses the JSON fallback only when a "
                   "probe validated it.")
    if tools == "json":
        lim.append("No native tool calling: tools run through the validated JSON fallback.")
    ev["tools"] = {"mode": tools, **tsrc}
    if (fs or {}).get("parallel_tool_calls") is not None:
        ev["tools"]["parallel_calls"] = bool(fs["parallel_tool_calls"])

    # ---- structured / reasoning / vision / retention ---------------------------------------------------------------------
    structured = bool(fs.get("structured")) if fresh else False
    ev["structured"] = ({"source": "probe", "value": structured} if fresh and fs.get("structured") is not None
                        else {"source": "none", "detail": "response_format has not been measured"})
    caps_now = catalog_svc.capabilities(m)
    declared_efforts = _declared_effort_levels(m, b, e_json, v, fs)
    # A context-profile preset (`--long`, `--max`) runs the same weights as its base: the base's effort list and default
    # apply to it unless the preset has its own entry (the same inheritance as the tool measurement above).
    twin_efforts = next((c for c in (_clean_efforts((table.get(r) or {}).get("effort_levels")) for r in twins) if c), [])
    twin_default = next((table[r].get("reasoning_default") for r in twins if (table.get(r) or {}).get("reasoning_default")), None)
    if not declared_efforts and twin_efforts:
        declared_efforts = twin_efforts
    prof_m = m.profile or {}
    if fresh and fs.get("reasoning") is not None:
        reasoning = bool(fs["reasoning"])
        ev["reasoning"] = {"source": "probe", "channel": fs.get("reasoning_channel"), "switch_off": fs.get("reasoning_switch_off")}
    elif isinstance(e_json.get("reasoning"), bool):
        reasoning = e_json["reasoning"]
        ev["reasoning"] = {"source": "models.json (configured, not measured)"}
    elif stale and ss.get("reasoning") is not None:
        reasoning = bool(ss["reasoning"])
        ev["reasoning"] = {"source": "probe (stale)"}
    elif any(isinstance((table.get(rid) or {}).get("reasoning"), bool) for rid in twins):
        twin = next(rid for rid in twins if isinstance((table.get(rid) or {}).get("reasoning"), bool))
        reasoning = table[twin]["reasoning"]
        ev["reasoning"] = {"source": "models.json (configured, not measured)", "inherited_from": twin}
    elif isinstance(prof_m.get("reasoning"), bool):
        reasoning = bool(prof_m["reasoning"])
        ev["reasoning"] = {"source": "admin"}
    elif isinstance(meta.get("reasoning"), bool):
        reasoning = bool(meta["reasoning"])
        ev["reasoning"] = {"source": "backend report"}
    elif "thinking" in caps_now or "reasoning" in caps_now:
        reasoning = True
        ev["reasoning"] = {"source": "backend capabilities"}
    elif declared_efforts:
        reasoning = True
        ev["reasoning"] = {"source": "configured effort_levels"}
    elif prof_m.get("reasoning_mode") in ("effort", "toggle"):
        reasoning = True
        ev["reasoning"] = {"source": "admin"}
    else:
        reasoning = False
        ev["reasoning"] = {"source": "none"}
    vision = "vision" in caps_now
    if vision:
        ev["vision"] = {"source": "router input modalities / models.json" if kind == "llamacpp" else "backend report"}
    retention = None
    if fresh and fs.get("multi_turn") is not None:
        retention, rsrc = bool(fs["multi_turn"]), "probe"
    elif isinstance(v.get("context_retention"), bool):
        retention, rsrc = v["context_retention"], "models.verified.json"
    if retention is not None:
        ev["retention"] = {"value": retention, "source": rsrc}
    if retention is False:
        lim.append("Loses earlier turns of a conversation (measured): not usable as an agent.")
    if isinstance(v.get("coding_agent_compatible"), bool):
        ev["coding_agent"] = {"value": v["coding_agent_compatible"], "source": "models.verified.json (real coding task)"}
    if pf:
        ev["perf"] = {k: pf[k] for k in ("gen_tps", "pp_tps", "ttft_ms", "load_s", "needle_pass", "quality", "quality_of", "date")
                      if pf.get(k) is not None}
        ev["perf"]["source"] = "profiles.json"
    if (fresh or stale):
        ps = fs or ss
        if ps.get("latency_s") is not None:
            ev.setdefault("perf", {})["probe_latency_s"] = ps.get("latency_s")
    if e_json.get("licence"):
        lim.append(f"Licence: {str(e_json['licence'])[:120]}")
        ev["licence"] = {"restricted": True, "source": "models.json"}
    if external:
        lim.append("Runs on an external service: Work content leaves this network.")
    if restricted:
        lim.append("Not offered to users; you can use it through your administrator permissions.")

    work_ready = tools != "none" and ctx >= min_ctx and retention is not False
    if ctx and ctx < min_ctx:
        lim.append(f"Its window ({ctx} tokens per request) is below the Work minimum ({min_ctx}).")
    elif not ctx:
        lim.append("Its context window is not known.")
        work_ready = False
    levels: list[str] = []
    if kind == "llamacpp":
        if not (fresh and fs.get("reasoning_switch_off") is False and not m.real_id.startswith("gpt-oss") and not declared_efforts):
            levels = lc.reasoning_levels(m.real_id, reasoning, effort_levels=declared_efforts)
    elif kind == "openai_compat":
        if declared_efforts:
            levels = declared_efforts
        elif prof_m.get("reasoning_mode") == "effort":
            levels = ["low", "medium", "high"]
        elif reasoning:
            if prof_m.get("reasoning_mode") == "toggle" or o.get("supports_enable_thinking") or o.get("reasoning_param") == "enable_thinking":
                levels = ["on", "off"]
            else:
                levels = ["low", "medium", "high"]
    elif kind == "ollama":
        if declared_efforts:
            levels = declared_efforts
        elif reasoning:
            levels = ["low", "medium", "high"] if "gpt-oss" in m.real_id.lower() else ["on", "off"]
    elif kind in ("sarness", "yaob"):
        if declared_efforts:
            levels = declared_efforts
        elif reasoning:
            levels = ["on", "off"]
    else:
        levels = declared_efforts if declared_efforts else (["on", "off"] if reasoning else [])
    r_mode, r_default, r_labels = _reasoning_meta_values(
        levels, reasoning, ev["reasoning"], prof_m.get("reasoning_default") or e_json.get("reasoning_default") or twin_default
        or meta.get("reasoning_default")
    )
    caps = ModelCaps(tools=tools, structured=structured, reasoning=reasoning, reasoning_levels=levels, vision=vision, streaming=True, context=ctx,
                     parallel=parallel, memory_gib=mem_gib, work_ready=work_ready, limitations=list(dict.fromkeys(lim)),
                     evidence=ev)
    caps.reasoning_mode = r_mode
    caps.reasoning_default = r_default
    caps.effort_labels = r_labels
    return ModelInfo(id=m.id, real_id=m.real_id, label=m.alias, family=family_of(m), backend_id=b.id, backend_kind=kind,
                     state=state, caps=caps)  # type: ignore[arg-type]


def _min_ctx(st, s) -> int:
    try:
        return int(st.settings.deployment(s, "work2.min_context") or DEFAULT_MIN_CONTEXT)
    except (KeyError, TypeError, ValueError):
        return DEFAULT_MIN_CONTEXT


def _build(st, s, pairs: list[tuple[Model, Backend, bool, bool]]) -> list[ModelInfo]:
    backends = {b.id: b for _, b, _, _ in pairs}
    res = {bid: residency(st, s, b) for bid, b in backends.items()}
    probes = _probe_rows(s, set(backends))
    mc = _min_ctx(st, s)
    infos = [_info(st, s, m, b, res=res.get(b.id), probes=probes, min_ctx=mc, restricted=r, external=x) for m, b, r, x in pairs]
    icons, logos = _icon_settings(st, s)
    for info, (m, *_rest) in zip(infos, pairs):
        info.icon = icon_of(m, icons, logos)
    return infos


def _icon_settings(st, s) -> tuple[dict, bool]:
    """The two settings Chat reads for model icons (routers/catalog.py): administrator uploads and developer logos."""
    try:
        return (st.settings.deployment(s, "models.provider_icons") or {}), bool(st.settings.deployment(s, "models.developer_logos"))
    except (KeyError, TypeError, ValueError):
        return {}, False


def icon_of(m: Model, icons: dict, logos: bool) -> dict | None:
    """The icon of one model, exactly as Chat computes it (catalog_svc.profile_of). Only icon fields are returned: an icon
    with no logo, upload or mark is None, which the page draws with its own fallback. An unreadable model gives None."""
    try:
        icon = catalog_svc.profile_of(m, icons, logos).get("icon")
    except Exception:  # one bad catalogue row must not hide every model's icon
        return None
    if not isinstance(icon, dict) or not any(icon.get(k) for k in ("asset", "logo", "mark", "tone")):
        return None
    return {k: v for k, v in icon.items() if v not in (None, "", False)}


# =========================================================================================================================
# Public API
# =========================================================================================================================

def list_models(st, s, principal, *, org_id: str | None = None) -> list[ModelInfo]:
    """Models this person may use in Work (same access rules as Chat: availability, enabled or models.use_all, grants for the
    chat mode, external-egress policy; plus the organisation's allow-list when `org_id` is given), INCLUDING the ones that are
    not work-ready, each with its limitations. Embedding / media models are never listed (they lack the chat capability)."""
    from ..models_tenancy import Org
    org = s.get(Org, org_id) if org_id else None
    by_model = catalog_svc.grants_by_model(s)
    pairs = []
    for m, b in services.accessible_models(s, principal, st, "work", include_hidden=False):
        if org is not None and not _allowed(org.policy, m.id):
            continue
        pairs.append((m, b, services.is_restricted(s, principal, m, "work", by_model.get(m.id, [])), services.is_external(m, b)))
    return _build(st, s, pairs)


def _allowed(policy: dict | None, model_id: str) -> bool:
    lst = (policy or {}).get("models")
    return lst is None or model_id in lst


def get_model(st, s, principal, model_id: str, *, org_id: str | None = None) -> ModelInfo | None:
    """One model by catalogue id, under the same access rules as list_models. None = unknown or not permitted (same answer)."""
    for i in list_models(st, s, principal, org_id=org_id):
        if i.id == model_id:
            return i
    return None


def info_for(st, s, model_id: str) -> ModelInfo | None:
    """One model WITHOUT an access check (the ModelClient re-checks access itself; admin probes). Hidden/disabled included."""
    m = s.get(Model, model_id)
    if m is None:
        return None
    b = s.get(Backend, m.backend_id)
    if b is None:
        return None
    return _build(st, s, [(m, b, False, services.is_external(m, b))])[0]


def _meets(i: ModelInfo, need: set[str]) -> bool:
    c = i.caps
    for n in need:
        if n.startswith("ctx>="):
            if c.context < int(n[5:]):
                return False
        elif n == "tools":
            if c.tools == "none":
                return False
        elif n == "native_tools":
            if c.tools != "native":
                return False
        elif n == "parallel_tools":
            if not (c.evidence.get("tools") or {}).get("parallel_calls"):
                return False
        elif n == "coding":
            if (c.evidence.get("coding_agent") or {}).get("value") is not True:
                return False
        elif n in ("structured", "reasoning", "vision"):
            if not getattr(c, n):
                return False
        else:
            raise ValueError(f"Unknown model requirement: {n}")
    return True


def _auto_avoid(i: ModelInfo, role_list: tuple[str, ...]) -> bool:
    """Never picked AUTOMATICALLY (an explicit choice still works): restricted licence, effectively-exclusive memory, and big
    models outside the role's preference list (investigation 03 7.2 'do not use in Work')."""
    ev = i.caps.evidence
    if (ev.get("licence") or {}).get("restricted"):
        return True
    mem = i.caps.memory_gib or 0
    return mem >= 80 or (mem >= 48 and i.real_id not in role_list)


def choose(st, s, principal, role: str, *, prefs: dict, pool: list[str] | None = None, need: set[str] = frozenset(),
           prefer_loaded: bool = True, exclude: set[str] = frozenset()) -> ModelInfo | None:
    """The model for one agent role, or None when no permitted, work-ready model meets the requirements.

    prefs (a profile's model_prefs merged with run state; all keys optional):
      <role>               explicit model id (catalogue id or router id) for this role: always honoured when it qualifies
      max_models_per_run   distinct models one run may use (default: setting work2.max_models_per_run, 2)
      in_run               model ids the run already uses (choose() then prefers them; at the cap it stays within them
                           unless none of them meets the requirements)
      avoid_family         family label to avoid (e.g. a reviewer from another family than the orchestrator)
      org_id               apply that organisation's model allow-list
    Residency: loaded/loading models and the run's own models come first among the role's suitable ones, and an unloaded model
    that would not pass the memory admission now is tried last, so a run does not make the router load and evict models."""
    if role not in ROLES:
        raise ValueError(f"Unknown role: {role}")
    need = set(need) | {"tools"}
    infos = list_models(st, s, principal, org_id=prefs.get("org_id"))
    pool_set = set(pool or [])

    def ok(i: ModelInfo) -> bool:
        if not i.caps.work_ready or i.state == "unavailable" or i.id in exclude or i.real_id in exclude:
            return False
        if pool and i.id not in pool_set and i.real_id not in pool_set:
            return False
        return _meets(i, need)

    explicit = prefs.get(role)
    if isinstance(explicit, str) and explicit:
        for i in infos:
            if explicit in (i.id, i.real_id) and ok(i):
                return i
    # Automatic choice stays within the catalogue's ENABLED models. A person holding models.use_all (owners, platform
    # admins) may use a disabled model, but only by naming it: otherwise every router variant (--long, --max, ...) and
    # every model the administrator switched off would be a candidate, and the router would load it next to the ones
    # already resident (measured on the live test instance: 30 work-ready models for the owner, 4 enabled).
    enabled = set(s.execute(select(Model.id).where(Model.enabled == True)).scalars())  # noqa: E712
    cands = [i for i in infos if ok(i) and i.id in enabled]
    if not cands:
        return None
    in_run = [x for x in (prefs.get("in_run") or []) if isinstance(x, str)]
    try:
        cap = int(prefs.get("max_models_per_run") or st.settings.deployment(s, "work2.max_models_per_run")
                  or DEFAULT_MAX_MODELS_PER_RUN)
    except (KeyError, TypeError, ValueError):
        cap = DEFAULT_MAX_MODELS_PER_RUN
    if len(set(in_run)) >= cap:
        mine = [i for i in cands if i.id in in_run or i.real_id in in_run]
        if mine:
            cands = mine
    role_list = ROLE_DEFAULTS.get(role, ())
    avail_mib = lc.mem_available_mib(_meminfo_path(st, s))
    avoid_family = prefs.get("avoid_family")

    def fits(i: ModelInfo) -> bool:
        if i.state in ("loaded", "loading") or i.backend_kind != "llamacpp" or avail_mib is None or i.caps.memory_gib is None:
            return True
        return avail_mib >= (i.caps.memory_gib + LOAD_HEADROOM_GIB) * 1024

    def key(i: ModelInfo):
        resident = i.state in ("loaded", "loading") or i.id in in_run or i.real_id in in_run
        coding = (i.caps.evidence.get("coding_agent") or {}).get("value") is True
        quality = (i.caps.evidence.get("perf") or {}).get("quality") or 0
        return (_auto_avoid(i, role_list),
                not fits(i),
                i.real_id not in role_list,
                bool(avoid_family) and i.family == avoid_family,
                role == "coding" and not coding,
                prefer_loaded and not resident,
                role_list.index(i.real_id) if i.real_id in role_list else 99,
                i.caps.tools != "native",
                -quality,
                i.label)

    return sorted(cands, key=key)[0]


def _meminfo_path(st, s) -> str:
    for b in s.execute(select(Backend).where(Backend.adapter == "llamacpp")).scalars():
        if (b.options or {}).get("meminfo_path"):
            return b.options["meminfo_path"]
    import os
    return os.environ.get("SEMECHKA_MEMINFO_PATH") or "/proc/meminfo"


def models_payload(infos: list[ModelInfo], *, include_reasoning_meta: bool = False) -> list[dict]:
    """The GET /api/work/v2/models shape (PLAN.md 5.1). No server paths, no keys."""
    out = []
    for i in infos:
        c = i.caps
        row = {"id": i.id, "label": i.label, "family": i.family, "backend": i.backend_kind, "backend_id": i.backend_id,
               "state": i.state, "context": c.context, "tools": c.tools, "structured": c.structured,
               "reasoning": c.reasoning, "reasoning_levels": list(c.reasoning_levels),
               "base": base_id(i.real_id) if i.backend_kind == "llamacpp" else i.real_id,
               "context_profile": context_profile(i.real_id) if i.backend_kind == "llamacpp" else "", "vision": c.vision, "streaming": c.streaming, "parallel": c.parallel,
               "memory_gib": c.memory_gib, "work_ready": c.work_ready, "limitations": list(c.limitations),
               "evidence": json.loads(json.dumps(c.evidence, default=str)),
               "icon": i.icon}
        if include_reasoning_meta:
            desc = reasoning_descriptor(i)
            row["reasoning_mode"] = desc["reasoning_mode"]
            row["reasoning_default"] = desc["reasoning_default"]
            row["effort_labels"] = desc["effort_labels"]
        out.append(row)
    return out


# =========================================================================================================================
# Probing (admin action; may load a model only with allow_load=True and enough memory)
# =========================================================================================================================

def _adapter_chat(st, ad, real_id: str, backend_id: str, model_pk: str, parallel: int):
    """A proto.Chat coroutine over the backend adapter, queued on the shared scheduler like any agent call."""
    async def chat(messages, *, tools=None, tool_choice=None, response_format=None, max_tokens=512, thinking=None,
                   parallel_tool_calls=None) -> dict:
        params: dict = {"max_tokens": max_tokens, "temperature": 0}
        if tools:
            params.update(tools=tools, tools_gate="probe")
            if tool_choice:
                params["tool_choice"] = tool_choice
            if parallel_tool_calls is not None:
                params["parallel_tool_calls"] = parallel_tool_calls
        if response_format:
            params["response_format"] = response_format
        if thinking is not None:
            params["thinking"] = thinking
        out = {"content": "", "reasoning": "", "tool_calls": [], "finish_reason": None, "usage": None, "ttft_s": None,
               "seconds": 0.0, "error": None}
        text, reas = [], []
        t0 = time.monotonic()
        try:
            async with st.scheduler.slot(backend_id=backend_id, user_id="work2-probe", rank=400, kind="probe", label="probe",
                                         user_label="Work probe", backend_limit=2, user_limit=2, max_wait=600, max_depth=500,
                                         model_id=model_pk, model_limit=parallel):
                t0 = time.monotonic()
                async for ev in ad.chat_stream(real_id, messages, params):
                    if ev["type"] == "delta":
                        if out["ttft_s"] is None and (ev.get("content") or ev.get("reasoning")):
                            out["ttft_s"] = round(time.monotonic() - t0, 3)
                        text.append(ev.get("content") or "")
                        reas.append(ev.get("reasoning") or "")
                    elif ev["type"] == "tool_calls":
                        out["tool_calls"] = list(ev.get("calls") or [])
                    elif ev["type"] == "done":
                        out["finish_reason"], out["usage"] = ev.get("finish_reason"), ev.get("usage")
        except AdapterError as e:
            out["error"] = str(e)[:300]
        except Exception as e:  # noqa: BLE001  (queue errors etc.: a failed request is a probe result)
            out["error"] = f"{type(e).__name__}: {str(e)[:200]}"
        out.update(content="".join(text), reasoning="".join(reas), seconds=round(time.monotonic() - t0, 3))
        return out
    return chat


def _probe_need_gib(b: Backend, m: Model) -> float | None:
    """Memory a load needs for the probe admission: the larger measured figure (profiles.json / verified), else the estimate."""
    o = b.options or {}
    if b.adapter == "yaob":
        return (_int(o.get("mem_need_mib")) or 8192) / 1024
    pf = profiles_index(o).get(m.real_id) or {}
    v = lc.verified_table(o).get(m.real_id) or {}
    vals = [float(pf["mem_gib"])] if isinstance(pf.get("mem_gib"), (int, float)) else []
    if isinstance(v.get("loaded_memory_mib"), (int, float)) and v["loaded_memory_mib"] > 0:
        vals.append(v["loaded_memory_mib"] / 1024)
    if vals:
        return max(vals)
    need, _ = lc.need_mib(m.real_id, o)
    return need / 1024 if need else None


async def probe(st, s, model_id: str, *, allow_load: bool, created_by: str = "", include: set[str] | None = None) -> ModelCaps:
    """Run the capability battery (proto.run_battery) against one model through its backend adapter, store the result in
    wk_model_probes and return the model's capabilities as they now stand.

    An unloaded model is probed only with allow_load=True, when MemAvailable >= model memory + 16 GiB and the router has a free
    instance slot (so nothing another person uses is evicted); a model this probe loaded is unloaded afterwards unless a
    Semechka request is using it. Raises ProbeError (code: not_found | unavailable | not_loaded | memory | busy | blocked)."""
    m = s.get(Model, model_id)
    b = s.get(Backend, m.backend_id) if m else None
    if m is None or b is None:
        raise ProbeError("not_found", "Unknown model.", 404)
    if "chat" not in catalog_svc.capabilities(m):
        raise ProbeError("unavailable", "Only chat models can be probed.", 422)
    real_id, mpk, bid, kind, opts = m.real_id, m.id, b.id, b.adapter, dict(b.options or {})
    ini = ini_table(opts) if kind == "llamacpp" else {}
    parallel = int((ini.get(real_id) or {}).get("parallel") or 1)
    need_gib = _probe_need_gib(b, m)
    ad = adapter_for(b, st)
    loaded_before = True
    if kind in ("llamacpp", "yaob"):
        await refresh_residency(st, bid)
        res = _cache(st).get(bid)
        if res is None or not res.ok:
            raise ProbeError("unavailable", (res.detail if res else "") or "The model service did not answer.", 503)
        state = res.states.get(real_id)
        if state is None:
            raise ProbeError("unavailable", "The model service does not list this model.", 404)
        loaded_before = state == "loaded"
        if not loaded_before:
            if not allow_load:
                raise ProbeError("not_loaded", "This model is not loaded. Probing it would load it: an administrator has to "
                                               "allow that explicitly.")
            if kind == "llamacpp":
                loaded = [k for k, v in res.states.items() if v in ("loaded", "loading")]
                if res.max_instances and len(loaded) >= res.max_instances:
                    raise ProbeError("busy", f"The model service already holds {len(loaded)} models (its limit): loading another "
                                             "would evict one that someone may be using. Nothing was loaded.")
            if need_gib is None:
                raise ProbeError("memory", "This model's memory need is unknown, so a load cannot be admitted. Nothing was loaded.")
            avail = lc.mem_available_mib(ad.meminfo)  # both adapters: backend option meminfo_path, env, /proc/meminfo
            if avail is None or avail < (need_gib + PROBE_HEADROOM_GIB) * 1024:
                have = f"{avail / 1024:.1f} GiB" if avail is not None else "an unknown amount"
                raise ProbeError("memory", f"Not enough free memory to load this model for a probe: it needs about {need_gib:.1f} GiB "
                                           f"plus {PROBE_HEADROOM_GIB:.0f} GiB kept free, and {have} is free. Nothing was loaded.")
    t0 = time.time()
    results = await proto.run_battery(_adapter_chat(st, ad, real_id, bid, mpk, parallel), include=include)
    results["loaded_by_probe"] = not loaded_before
    if not loaded_before and kind in ("llamacpp", "yaob"):
        # Leave the machine as it was: unload what this probe loaded, unless a Semechka request is using it right now.
        busy = (st.scheduler.model_load(bid).get(mpk) or {}).get("running", 0)
        if busy:
            results["unloaded_after"] = False
            results["unload_note"] = "left loaded: a Semechka request is using it"
        else:
            try:
                await ad.unload(real_id)
                results["unloaded_after"] = True
            except AdapterError as e:
                results["unloaded_after"] = False
                results["unload_note"] = str(e)[:160]
    if kind in ("llamacpp", "yaob"):
        await refresh_residency(st, bid)
    with st.db.session() as ws:
        b2, m2 = ws.get(Backend, bid), ws.get(Model, mpk)
        res2 = residency(st, ws, b2) if kind in ("llamacpp", "yaob") else None
        c_ctx, c_par, c_build = _config_of(b2, m2, ini_table(b2.options or {}) if kind == "llamacpp" else {}, res2)
        row = WkModelProbe(backend_id=bid, model_id=mpk, real_id=real_id, fingerprint=proto.fingerprint(real_id, c_ctx, c_par, c_build),
                           ctx_size=c_ctx, parallel=c_par, build=c_build, verdict=str(results["summary"].get("verdict") or ""),
                           results=json.loads(json.dumps(results, default=str)), source="probe", created_by=created_by,
                           probed_at=t0)
        ws.add(row)
        ws.commit()
        info = _build(st, ws, [(m2, b2, False, services.is_external(m2, b2))])[0]
    return info.caps


def import_probe_results(st, s, path: str | Path, *, created_by: str = "import") -> dict:
    """Load `scripts/spark/work2_probe.py --json` output into wk_model_probes for every llama.cpp router backend. Rows are
    matched by router id (real_id); a result already imported (same backend, id, fingerprint and time) is skipped.
    -> {"imported", "skipped", "not_probed": [{id, reason}], "unknown_ids": [...]}. Commits."""
    data = json.loads(Path(path).expanduser().read_text())
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise ValueError("Not a work2_probe.py result file (no 'results' list).")
    routers = list(s.execute(select(Backend).where(Backend.adapter == "llamacpp")).scalars())
    if not routers:
        raise ValueError("No llama.cpp router backend is configured here.")
    out = {"imported": 0, "skipped": 0, "not_probed": [], "unknown_ids": []}
    for r in data["results"]:
        rid = r.get("real_id")
        if not isinstance(rid, str):
            continue
        if not r.get("battery"):
            out["not_probed"].append({"id": rid, "reason": r.get("not_probed") or "no battery result"})
            continue
        bat = dict(r["battery"])
        if isinstance(bat.get("tests"), dict) and bat["tests"]:
            fresh_summary = proto.summarize(bat["tests"])  # today's rules decide what a stored battery means
            if fresh_summary != bat.get("summary"):
                bat["summary"], bat["summary_recomputed"] = fresh_summary, True
        known = False
        for b in routers:
            m = s.execute(select(Model).where(Model.backend_id == b.id, Model.real_id == rid)).scalars().first()
            known = known or m is not None
            fp, ts = str(r.get("fingerprint") or ""), float(r.get("probed_at") or time.time())
            dup = s.execute(select(WkModelProbe.id).where(WkModelProbe.backend_id == b.id, WkModelProbe.real_id == rid,
                                                          WkModelProbe.fingerprint == fp, WkModelProbe.probed_at == ts)).first()
            if dup:
                out["skipped"] += 1
                continue
            results = dict(bat)
            for k in ("n_ctx", "memory", "loaded_by_probe", "unloaded_after", "state_before"):
                if k in r:
                    results[k] = r[k]
            s.add(WkModelProbe(backend_id=b.id, model_id=m.id if m else "", real_id=rid, fingerprint=fp,
                               ctx_size=int(r.get("ctx_size") or 0), parallel=int(r.get("parallel") or 0),
                               build=str(r.get("build") or "")[:80], verdict=str((bat.get("summary") or {}).get("verdict") or ""),
                               results=json.loads(json.dumps(results, default=str)), source="import", created_by=created_by,
                               probed_at=ts))
            out["imported"] += 1
        if not known:
            out["unknown_ids"].append(rid)
    s.commit()
    _cache(st).clear()
    return out


def caps_dict(caps: ModelCaps) -> dict:
    """ModelCaps as JSON-safe dict (for the probe route's answer)."""
    return json.loads(json.dumps(asdict(caps), default=str))
