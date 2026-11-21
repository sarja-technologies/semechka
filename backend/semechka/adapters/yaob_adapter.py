"""Reusable standalone Yaob model adapter (cognitive core + Modular Persistent Network).

Every Yaob release (Yaob Origin N119M, Yaob Next N10K-C4B, Yaob N10K, and future releases) is treated as a complete,
independently selectable AI model in Semechka:

  * resolves the Yaob release manifest (when configured) and live backend `/status` + `/v1/models`
  * checks backend health and automatically starts the managed systemd user service if stopped/crashed
  * ensures sufficient memory headroom before loading (safely unloading idle non-busy peer cores only if tight)
  * automatically triggers loading of the cognitive core, frozen encoder and MPN network when unloaded
  * verifies MPN initialisation end-to-end (never silently bypassing MPN for MPN-backed Yaob models)
  * streams `{"type": "status", "state": "loading", ...}` events during cold start so Semechka never hangs silently
  * forwards Yaob stream extensions (`status`, `sources`, `provenance`, `timing.tokens_per_s`) and `web_search`
  * recovers automatically from a transient backend crash before the first token

Options in `backends.options` (all optional, per-release reusable):
  systemd_unit      user systemd unit to start on demand for loopback backends (e.g. `yaob-mpn14b.service`)
  manifest_path     path to the release's `MANIFEST.json`
  mem_need_mib      estimated memory required to load core + encoder (default 8192)
  mem_headroom_mib  minimum free memory to keep after loading (default 8192)
  meminfo_path      path to meminfo (default `/proc/meminfo`)
  load_timeout_s    maximum wait for backend start + core/MPN load (default 240)
  peer_yaob_urls    optional list of peer Yaob base URLs/configs eligible for idle unload when memory is tight
  admission         false disables the memory check (default true)
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import yaob
from .base import Adapter, AdapterError, DiscoveredModel, Manifest
from .llamacpp import gib, mem_available_mib, mem_total_mib
from .openai_compat import _headers, _scrub, _short

_SAMPLING = ("temperature", "top_p", "max_tokens", "seed", "presence_penalty", "frequency_penalty", "stop")
_EXTRA = ("top_k", "min_p", "repeat_penalty")

DEFAULT_MEM_NEED_MIB = 8192
DEFAULT_HEADROOM_MIB = 8192
DEFAULT_LOAD_TIMEOUT = 240.0
BACKEND_START_TIMEOUT = 35.0
POLL_SECONDS = 1.0
STATUS_EVERY = 2.0
LOAD_FAIL_GRACE = 5.0

_LOAD_LOCKS: dict[str, asyncio.Lock] = {}
_MANIFEST_CACHE: dict[str, tuple[float, dict]] = {}


def _is_loopback_url(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host in ("127.0.0.1", "localhost", "::1")


def _read_manifest(path_str: str | None) -> dict:
    if not path_str:
        return {}
    p = Path(path_str).expanduser()
    try:
        mt = p.stat().st_mtime
    except OSError:
        return {}
    hit = _MANIFEST_CACHE.get(str(p))
    if hit and hit[0] == mt:
        return hit[1]
    try:
        data = json.loads(p.read_text())
        if isinstance(data, dict):
            _MANIFEST_CACHE[str(p)] = (mt, data)
            return data
    except (OSError, ValueError):
        pass
    return {}


def _spark_control_block_reason(unit: str | None) -> str | None:
    """Respect explicit human hard-blocks in Spark Control policy.json, if present."""
    if not unit:
        return None
    policy_path = Path(os.environ.get("SPARK_CONTROL_HOME") or Path.home() / ".config/spark-control") / "policy.json"
    try:
        data = json.loads(policy_path.read_text())
    except (OSError, ValueError):
        return None
    blocked = data.get("blocked")
    if not isinstance(blocked, dict) or not blocked:
        return None
    stem = unit.removesuffix(".service")
    candidates = {unit, stem, f"unit:{unit}", f"workload:{stem}", f"yaob:{stem}"}
    if stem == "mpn-studio-runtime":
        candidates.update({"mpn-studio", "workload:mpn-studio"})
    for k, v in blocked.items():
        if k in candidates or stem in str(k):
            reason = v.get("reason") if isinstance(v, dict) else str(v)
            return reason or "Blocked by Spark Control policy"
    return None


def _requires_mpn(model: str | None) -> bool:
    """True unless the model id explicitly requests the core-only ablation."""
    if not model:
        return True
    return not model.endswith("-core")


def _requires_origin_mpn(model: str | None) -> bool:
    if not model:
        return False
    return model in ("yaob-origin", "yaob-c4b-mpn14b", "yaob-origin-rag")


def _extract_components(st: dict | None, model: str | None = None) -> dict:
    """Normalise component readiness across Yaob Origin, Yaob Next, and MPN Studio runtimes."""
    if not isinstance(st, dict):
        return {"backend": False, "core": False, "encoder": False, "mpn": False,
                "loading": False, "ready": False, "error": None}
    core_d = st.get("core") if isinstance(st.get("core"), dict) else {}
    enc_d = st.get("encoder") if isinstance(st.get("encoder"), dict) else {}
    mpn_d = st.get("mpn") if isinstance(st.get("mpn"), dict) else {}

    core_ok = bool(core_d.get("loaded"))
    # yaobnext reports encoder.loaded; mpn-studio-runtime reports encoder.loaded or encoder.name/dim once loaded
    if "loaded" in enc_d:
        enc_ok = bool(enc_d.get("loaded"))
    else:
        enc_ok = bool(enc_d.get("name") or enc_d.get("dim")) or (core_ok and bool(st.get("ready")))

    # MPN network readiness: never silently bypassed for MPN models.
    if not _requires_mpn(model):
        mpn_ok = True
    else:
        if "loaded" in mpn_d:
            base_mpn = bool(mpn_d.get("loaded"))
        else:
            # Older yaobnext / mpn-studio status shapes
            has_net = bool(st.get("network"))
            has_ck = bool(st.get("checkpoint"))
            base_mpn = (has_net and has_ck) or bool(st.get("checkpoint") and core_ok)
        if _requires_origin_mpn(model):
            has_origin = bool(mpn_d.get("origin") or st.get("mpn14b"))
            oh = mpn_d.get("origin_health") if isinstance(mpn_d.get("origin_health"), dict) else None
            origin_ok = has_origin and (True if oh is None else bool(oh.get("ok")))
            mpn_ok = base_mpn and origin_ok
        else:
            mpn_ok = base_mpn

    loading = bool(st.get("loading"))
    err = st.get("last_error") or st.get("startup_error")
    ready = core_ok and enc_ok and mpn_ok and not loading
    return {"backend": True, "core": core_ok, "encoder": enc_ok, "mpn": mpn_ok,
            "loading": loading, "ready": ready, "error": str(err)[:240] if err else None}


class YaobAdapter(Adapter):
    manifest = Manifest(
        id="yaob",
        name="Yaob (Cognitive Core + MPN)",
        model_load=True,
        model_unload=True,
        multi_model=True,
        reports_usage_tokens=True,
        reports_timings=True,
        model_metadata=[
            "display_name", "identity", "capabilities", "owned_by", "yaob", "runtime",
            "context", "context_trained", "params", "quantization", "loaded", "mpn_ready", "version",
        ],
        notes="Standalone Yaob model adapter. Automatically starts the managed Yaob backend if stopped, loads the "
              "cognitive core and encoder, verifies the MPN network is mounted, and routes requests end-to-end.",
    )

    @property
    def root(self) -> str:
        return self.base_url.removesuffix("/v1")

    @property
    def v1(self) -> str:
        return self.root + "/v1"

    @property
    def systemd_unit(self) -> str | None:
        u = self.options.get("systemd_unit")
        return str(u).strip() if isinstance(u, str) and u.strip() else None

    @property
    def meminfo(self) -> str:
        return self.options.get("meminfo_path") or os.environ.get("SEMECHKA_MEMINFO_PATH") or "/proc/meminfo"

    def manifest_data(self) -> dict:
        return _read_manifest(self.options.get("manifest_path"))

    # ---- low-level probes -----------------------------------------------------------------------------------------
    async def _fetch_status(self, timeout: float = 5.0) -> dict | None:
        try:
            async with httpx.AsyncClient(timeout=timeout) as c:
                r = await c.get(self.root + "/status", headers=_headers(self.api_key))
            if r.status_code == 200:
                d = r.json()
                return d if isinstance(d, dict) else None
            if r.status_code in (401, 403):
                raise AdapterError("The Yaob service rejected the API key.", status=502, kind="auth")
        except AdapterError:
            raise
        except (httpx.HTTPError, ValueError):
            return None
        return None

    async def _health_ok(self, timeout: float = 4.0) -> bool:
        try:
            async with httpx.AsyncClient(timeout=timeout) as c:
                r = await c.get(self.root + "/health")
            return r.status_code == 200
        except httpx.HTTPError:
            return False

    async def _models_raw(self, timeout: float = 8.0) -> list[dict]:
        try:
            async with httpx.AsyncClient(timeout=timeout) as c:
                r = await c.get(self.v1 + "/models", headers=_headers(self.api_key))
        except httpx.HTTPError as e:
            raise AdapterError(f"Yaob backend unreachable: {_short(e)}", kind="unreachable") from e
        if r.status_code in (401, 403):
            raise AdapterError("The Yaob service rejected the API key.", kind="auth")
        if r.status_code >= 400:
            raise AdapterError(f"The Yaob service answered HTTP {r.status_code} to /v1/models.")
        try:
            return [m for m in r.json().get("data", []) if isinstance(m, dict) and isinstance(m.get("id"), str)]
        except ValueError as e:
            raise AdapterError("The Yaob service returned an unreadable model list.") from e

    # ---- backend startup & memory management ----------------------------------------------------------------------
    async def _start_backend(self) -> dict:
        unit = self.systemd_unit
        if not unit or not _is_loopback_url(self.root):
            raise AdapterError(
                f"Yaob backend at {self.root} is unreachable and has no local service configured for automatic startup.",
                status=502, kind="unreachable",
            )
        reason = _spark_control_block_reason(unit)
        if reason:
            raise AdapterError(
                f"Yaob service {unit} is blocked by Spark Control ({reason}). Resume it in Spark Control first.",
                status=503, kind="blocked",
            )
        try:
            proc = await asyncio.create_subprocess_exec(
                "systemctl", "--user", "start", unit,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=20.0)
        except FileNotFoundError as e:
            raise AdapterError("systemctl is not available to start the Yaob backend.", status=502, kind="unreachable") from e
        except asyncio.TimeoutError as e:
            raise AdapterError(f"Timed out starting Yaob service {unit}.", status=504, kind="timeout") from e
        if proc.returncode != 0:
            err = (stderr or b"").decode(errors="replace").strip()[:200]
            raise AdapterError(f"Failed to start Yaob service {unit}: {err or f'exit code {proc.returncode}'}",
                               status=502, kind="unreachable")
        deadline = time.monotonic() + BACKEND_START_TIMEOUT
        while time.monotonic() < deadline:
            st = await self._fetch_status(timeout=3.0)
            if st is not None:
                return st
            await asyncio.sleep(0.5)
        raise AdapterError(f"Yaob service {unit} started, but its API at {self.root} did not become reachable.",
                           status=504, kind="unreachable")

    async def _maybe_free_memory(self) -> None:
        """If memory is tight before loading, safely unload idle (0 active requests) peer Yaob cores."""
        if self.options.get("admission") is False:
            return
        need = int(self.options.get("mem_need_mib") or DEFAULT_MEM_NEED_MIB)
        headroom = int(self.options.get("mem_headroom_mib") or DEFAULT_HEADROOM_MIB)
        avail = mem_available_mib(self.meminfo)
        if avail is None or avail - need >= headroom:
            return
        peers = self.options.get("peer_yaob_urls") or []
        for peer in peers:
            url = (peer.get("url") if isinstance(peer, dict) else str(peer)).rstrip("/").removesuffix("/v1")
            key = peer.get("api_key") if isinstance(peer, dict) else self.api_key
            if not url or url == self.root:
                continue
            try:
                async with httpx.AsyncClient(timeout=5.0) as c:
                    sr = await c.get(url + "/status", headers=_headers(key))
                    if sr.status_code != 200:
                        continue
                    pst = sr.json()
                    reqs = pst.get("requests") or {}
                    active = int(reqs.get("active") or 0)
                    queued = int(reqs.get("queued") or 0)
                    loaded = bool((pst.get("core") or {}).get("loaded"))
                    if loaded and active == 0 and queued == 0 and not pst.get("loading"):
                        ur = await c.post(url + "/api/unload", headers=_headers(key))
                        if ur.status_code == 404:
                            await c.post(url + "/unload", headers=_headers(key))
                        await asyncio.sleep(1.5)
            except (httpx.HTTPError, ValueError):
                continue
            avail = mem_available_mib(self.meminfo)
            if avail is not None and avail - need >= headroom:
                return
        avail = mem_available_mib(self.meminfo)
        if avail is not None and avail - need < headroom:
            raise AdapterError(
                f"Not enough free memory to load Yaob: needs about {gib(need)} (with {gib(headroom)} headroom), "
                f"and {gib(avail)} is free. Unload another model and try again.",
                status=503, kind="memory",
            )

    async def _trigger_load(self) -> None:
        """Ask the Yaob backend to start loading asynchronously (works for yaobnext and mpn-studio-runtime)."""
        async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=5)) as c:
            try:
                r = await c.post(self.root + "/api/load", json={"async": True}, headers=_headers(self.api_key))
                if r.status_code == 404:
                    r = await c.post(self.root + "/load", json={"async": True}, headers=_headers(self.api_key))
            except httpx.HTTPError as e:
                raise AdapterError(f"Could not trigger Yaob load: {_short(e)}", kind="unreachable") from e
            if r.status_code in (401, 403):
                raise AdapterError("The Yaob service rejected the API key.", kind="auth")
            if r.status_code >= 400:
                text = r.text[:240]
                raise AdapterError(f"Yaob refused to load ({r.status_code}): {_scrub(text)}", kind="load_failed")

    # ---- public lifecycle & readiness -----------------------------------------------------------------------------
    async def readiness(self, model: str | None = None) -> dict:
        """Non-mutating end-to-end readiness snapshot for UI and API callers."""
        try:
            st = await self._fetch_status(timeout=4.0)
        except AdapterError as e:
            return {"state": "error", "ready": False, "detail": str(e), "error": str(e),
                    "components": {"backend": False, "core": False, "encoder": False, "mpn": False}}
        if st is None:
            detail = "Standby (service stopped; will start automatically)" if self.systemd_unit else "Backend unreachable"
            return {"state": "idle" if self.systemd_unit else "error", "ready": False, "detail": detail,
                    "error": None if self.systemd_unit else "Yaob backend is unreachable.",
                    "components": {"backend": False, "core": False, "encoder": False, "mpn": False}}
        comp = _extract_components(st, model)
        if comp["loading"]:
            return {"state": "loading", "ready": False, "detail": "Loading cognitive core and MPN network…",
                    "error": None, "components": {k: comp[k] for k in ("backend", "core", "encoder", "mpn")}}
        if comp["ready"]:
            # Require end-to-end /health check before declaring Ready.
            if await self._health_ok(timeout=3.0):
                return {"state": "ready", "ready": True, "detail": "Ready", "error": None,
                        "components": {k: comp[k] for k in ("backend", "core", "encoder", "mpn")}}
            return {"state": "loading", "ready": False, "detail": "Waiting for end-to-end health check…",
                    "error": None, "components": {k: comp[k] for k in ("backend", "core", "encoder", "mpn")}}
        if comp["error"]:
            return {"state": "error", "ready": False, "detail": comp["error"], "error": comp["error"],
                    "components": {k: comp[k] for k in ("backend", "core", "encoder", "mpn")}}
        return {"state": "idle", "ready": False, "detail": "Core unloaded (will load automatically)", "error": None,
                "components": {k: comp[k] for k in ("backend", "core", "encoder", "mpn")}}

    async def ensure_ready(self, model: str | None = None):
        """Async generator of loading status events; returns only after backend + core + encoder + MPN pass /health."""
        t0 = time.monotonic()
        timeout = float(self.options.get("load_timeout_s") or DEFAULT_LOAD_TIMEOUT)

        # Fast path without acquiring the load lock when everything is already healthy.
        st = await self._fetch_status(timeout=4.0)
        if st is not None:
            comp = _extract_components(st, model)
            if comp["ready"] and await self._health_ok(timeout=3.0):
                return

        lock = _LOAD_LOCKS.setdefault(self.root, asyncio.Lock())
        if lock.locked():
            # A concurrent request is already loading this Yaob runtime: announce loading once and await the same load.
            yield {"type": "status", "state": "loading", "phase": "loading_core",
                   "model": model or "", "elapsed": 0.0}
        async with lock:
            st = await self._fetch_status(timeout=4.0)
            if st is None:
                yield {"type": "status", "state": "loading", "phase": "starting_backend",
                       "model": model or "", "elapsed": round(time.monotonic() - t0, 1)}
                st = await self._start_backend()

            comp = _extract_components(st, model)
            if comp["ready"] and await self._health_ok(timeout=3.0):
                return

            load_started_at = time.monotonic()
            if not comp["loading"]:
                await self._maybe_free_memory()
                yield {"type": "status", "state": "loading", "phase": "loading_core",
                       "model": model or "", "elapsed": round(time.monotonic() - t0, 1)}
                await self._trigger_load()
                load_started_at = time.monotonic()
            else:
                yield {"type": "status", "state": "loading", "phase": "loading_core",
                       "model": model or "", "elapsed": round(time.monotonic() - t0, 1)}

            last_emit = time.monotonic()
            while True:
                await asyncio.sleep(POLL_SECONDS)
                now = time.monotonic()
                elapsed = now - t0
                st = await self._fetch_status(timeout=5.0)
                if st is None:
                    if elapsed > timeout:
                        raise AdapterError("Yaob backend stopped responding while loading.", status=502, kind="load_failed")
                    if now - last_emit >= STATUS_EVERY:
                        last_emit = now
                        yield {"type": "status", "state": "loading", "phase": "starting_backend",
                               "model": model or "", "elapsed": round(elapsed, 1)}
                    continue

                comp = _extract_components(st, model)
                if comp["ready"] and await self._health_ok(timeout=3.0):
                    return

                if not comp["loading"]:
                    if comp["core"] and comp["encoder"] and not comp["mpn"]:
                        raise AdapterError(
                            "Yaob cognitive core loaded, but the MPN network failed to initialise. "
                            "Refusing to bypass MPN.",
                            status=503, kind="load_failed",
                        )
                    if not comp["core"] and (now - load_started_at) > LOAD_FAIL_GRACE:
                        err = comp["error"] or "The Yaob cognitive core failed to load."
                        raise AdapterError(err, status=503, kind="load_failed")

                if elapsed > timeout:
                    raise AdapterError(f"Yaob did not finish loading within {int(timeout)} seconds.",
                                       status=504, kind="timeout")

                if now - last_emit >= STATUS_EVERY:
                    last_emit = now
                    phase = "mounting_mpn" if (comp["core"] and not comp["mpn"]) else "loading_core"
                    yield {"type": "status", "state": "loading", "phase": phase,
                           "model": model or "", "elapsed": round(elapsed, 1)}

    async def health(self) -> dict:
        try:
            st = await self._fetch_status(timeout=5.0)
        except AdapterError as e:
            return {"ok": False, "version": None, "detail": str(e)}
        if st is None:
            if self.systemd_unit:
                return {"ok": False, "version": None, "detail": f"service stopped ({self.systemd_unit}; starts on demand)"}
            return {"ok": False, "version": None, "detail": "unreachable"}
        comp = _extract_components(st)
        ver = st.get("version") or (self.manifest_data().get("version"))
        if comp["ready"] and await self._health_ok(timeout=3.0):
            return {"ok": True, "version": ver, "detail": "ready", "ready": True, "components": comp}
        if comp["loading"]:
            return {"ok": True, "version": ver, "detail": "loading", "ready": False, "components": comp}
        return {"ok": True, "version": ver, "detail": "standby (core loads automatically)", "ready": False, "components": comp}

    async def status(self) -> dict | None:
        st = await self._fetch_status(timeout=5.0)
        if st is None:
            return None
        comp = _extract_components(st)
        try:
            models = await self._models_raw(timeout=5.0)
            chosen, legacy_ids = yaob.select_canonical_release(models, status=st, primary_model=self.options.get("primary_model"))
            mids = ([chosen["id"], *legacy_ids] if chosen else [m["id"] for m in models])
            mids = list(dict.fromkeys(mids))
        except AdapterError:
            mids = [st["model"]] if st.get("model") else []
        ready = comp["ready"] and await self._health_ok(timeout=3.0)
        avail, total = mem_available_mib(self.meminfo), mem_total_mib(self.meminfo)
        active = int(((st.get("requests") or {}).get("active")) or 0)
        return {
            "engine": {"version": f"Yaob {st.get('version') or ''}".strip(), "yaob": True},
            "memory": {k: v for k, v in {"total_mb": total, "available_mb": avail}.items() if v is not None},
            "llm": {
                "state": "ready" if ready else ("loading" if comp["loading"] else ("error" if comp["error"] else "stopped")),
                "loaded": mids if ready else [],
                "loading": mids if comp["loading"] else [],
                "active_streams": active,
                "components": {k: comp[k] for k in ("backend", "core", "encoder", "mpn")},
            },
            "health": "ok" if ready else ("loading" if comp["loading"] else "standby"),
        }

    async def discover(self) -> list[DiscoveredModel]:
        st = await self._fetch_status(timeout=5.0)
        if st is None and self.systemd_unit and _is_loopback_url(self.root):
            st = await self._start_backend()
        rows = await self._models_raw(timeout=10.0)
        man = self.manifest_data()
        core_man = man.get("core") if isinstance(man.get("core"), dict) else {}

        # One Yaob backend release = ONE standalone user-facing model (internal -core/-retrieval/-rag variants and
        # duplicate/legacy aliases are collapsed into the single canonical release).
        chosen, legacy_ids = yaob.select_canonical_release(rows, status=st, primary_model=self.options.get("primary_model"))
        if chosen is None:
            return []
        canonical_id = chosen["id"]
        # If an operator configured an explicit primary_model id (e.g. legacy id yaob-c4b-mpn14b kept for existing rows),
        # keep it as real_id and record the peer canonical id in legacy_ids so nothing duplicates.
        pref = self.options.get("primary_model")
        real_id = pref if isinstance(pref, str) and pref in (canonical_id, *legacy_ids) else canonical_id
        all_aliases = sorted(set(x for x in (canonical_id, *legacy_ids) if x != real_id))

        m = chosen
        meta: dict = {"yaob": True, "runtime": "yaob", "canonical_id": canonical_id}
        if all_aliases:
            meta["legacy_ids"] = all_aliases
        if m.get("owned_by"):
            meta["owned_by"] = m["owned_by"]
        mm = m.get("meta") if isinstance(m.get("meta"), dict) else {}
        if mm.get("n_ctx"):
            meta["context"] = int(mm["n_ctx"])
        if mm.get("n_ctx_train"):
            meta["context_trained"] = int(mm["n_ctx_train"])
        if mm.get("n_params"):
            meta["params"] = int(mm["n_params"])
        if core_man.get("quantization"):
            meta["quantization"] = core_man["quantization"]
        if core_man.get("parameters") and "params" not in meta:
            meta["params"] = int(core_man["parameters"])
        if st and isinstance(st.get("budget"), dict) and st["budget"].get("context_tokens") and "context" not in meta:
            meta["context"] = int(st["budget"]["context_tokens"])
        if st and st.get("version"):
            meta["yaob_version"] = st["version"]
        meta.update(yaob.discovered_meta(m))
        if not meta.get("display_name") and isinstance(m.get("name"), str):
            meta["display_name"] = m["name"]
        caps = ["chat"]
        if "vision" in (meta.get("capabilities") or []):
            caps.append("vision")
        meta = {k: v for k, v in meta.items() if v is not None}
        mcomp = _extract_components(st, real_id) if st else {"ready": False}
        return [DiscoveredModel(
            real_id=real_id,
            capabilities=caps,
            meta=meta,
            external=bool(self.options.get("external")),
            loaded=bool(mcomp["ready"]),
        )]

    async def load(self, model: str, ctx: int | None = None) -> dict:
        async for _ in self.ensure_ready(model):
            pass
        return {"loaded": True, "model": model}

    async def unload(self, model: str) -> dict:
        st = await self._fetch_status(timeout=5.0)
        if st is None:
            return {"unloaded": True}
        active = int(((st.get("requests") or {}).get("active")) or 0)
        if active > 0:
            raise AdapterError(f"Yaob is writing {active} reply right now; wait for it to finish before unloading.",
                               status=409, kind="busy")
        try:
            async with httpx.AsyncClient(timeout=30.0) as c:
                r = await c.post(self.root + "/api/unload", headers=_headers(self.api_key))
                if r.status_code == 404:
                    r = await c.post(self.root + "/unload", headers=_headers(self.api_key))
        except httpx.HTTPError as e:
            raise AdapterError(f"Could not unload Yaob: {_short(e)}", kind="unreachable") from e
        if r.status_code >= 400:
            raise AdapterError(f"Yaob refused unload ({r.status_code}): {_scrub(r.text)}",
                               status=409 if r.status_code == 409 else 502,
                               kind="busy" if r.status_code == 409 else "backend_error")
        return {"unloaded": True}

    # ---- inference ------------------------------------------------------------------------------------------------
    async def chat_stream(self, model: str, messages: list[dict], params: dict):
        body = {"model": model, "messages": messages, "stream": True, "stream_options": {"include_usage": True}}
        for k in _SAMPLING + _EXTRA:
            if params.get(k) is not None:
                body[k] = params[k]
        if params.get("web_search") in yaob.WEB_MODES:
            body["web_search"] = params["web_search"]

        for attempt in range(2):
            async for ev in self.ensure_ready(model):
                yield ev

            usage = timings = finish = None
            provenance = None
            emitted_any = False
            try:
                async with httpx.AsyncClient(timeout=httpx.Timeout(600, connect=10)) as c:
                    async with c.stream("POST", self.v1 + "/chat/completions", json=body,
                                        headers=_headers(self.api_key)) as r:
                        if r.status_code >= 400:
                            text = (await r.aread()).decode(errors="replace")[:300]
                            # If the core was unloaded/crashed in the tiny race window after ensure_ready, recover once.
                            if attempt == 0 and r.status_code == 503 and "not loaded" in text.lower():
                                continue
                            raise AdapterError(f"Backend returned {r.status_code}: {_scrub(text)}")
                        async for line in r.aiter_lines():
                            if not line.startswith("data:"):
                                continue
                            payload = line[5:].strip()
                            if payload == "[DONE]":
                                break
                            try:
                                ch = json.loads(payload)
                            except ValueError:
                                continue
                            if not isinstance(ch, dict):
                                continue
                            if isinstance(ch.get("error"), dict):
                                msg = str(ch["error"].get("message") or "Yaob inference failed.")
                                raise AdapterError(_scrub(msg))
                            if "yaob" in ch:
                                yext = ch.get("yaob")
                                tps = yaob.generation_speed(yext)
                                if tps and not (timings or {}).get("predicted_per_second"):
                                    timings = {**(timings or {}), "predicted_per_second": tps}
                                for ev in yaob.stream_events(yext):
                                    if ev["type"] == "provenance":
                                        provenance = ev["id"]
                                    else:
                                        yield ev
                            for choice in ch.get("choices") or []:
                                d = choice.get("delta") or {}
                                c_, r_ = d.get("content") or "", d.get("reasoning_content") or d.get("reasoning") or ""
                                if c_ or r_:
                                    emitted_any = True
                                    yield {"type": "delta", "content": c_, "reasoning": r_}
                                if choice.get("finish_reason"):
                                    finish = choice["finish_reason"]
                            if ch.get("usage"):
                                usage = {"prompt_tokens": ch["usage"].get("prompt_tokens"),
                                         "completion_tokens": ch["usage"].get("completion_tokens")}
                            if ch.get("timings"):
                                t = ch["timings"]
                                timings = {"prompt_per_second": t.get("prompt_per_second"),
                                           "predicted_per_second": t.get("predicted_per_second")}
                done = {"type": "done", "finish_reason": finish, "usage": usage, "timings": timings}
                if provenance:
                    done["provenance"] = provenance
                yield done
                return
            except AdapterError:
                raise
            except httpx.HTTPError as e:
                if attempt == 0 and not emitted_any:
                    # Backend crashed/dropped connection before any token: attempt automatic recovery once.
                    continue
                raise AdapterError(f"Yaob backend unreachable: {_short(e)}", kind="unreachable") from e
