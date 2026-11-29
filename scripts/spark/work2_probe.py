#!/usr/bin/env python3
"""Measure what Work can use each router model for: the capability battery of semechka/work/proto.py run ON the Spark against the
llama.cpp router (standard library only; proto.py is loaded by path, so Semechka need not be installed).

    work2_probe.py --states                      (read-only: router build, instance limit, each model's state; loads nothing)
    work2_probe.py --model ID [--model ID ...] [--allow-load] [--json] [--out FILE]
        [--router http://127.0.0.1:8080] [--key-file ~/spark-llm/work.key] [--spark-llm-dir ~/spark-llm]
        [--headroom-gib 16] [--floor-gib 12] [--proto PATH/proto.py]

Per model, in order:
  1. reads the router state; a model that is already loaded is probed as it is and NEVER unloaded (someone may be using it);
  2. an unloaded model is loaded only with --allow-load and only when
       * `spark-run --status` reports nothing Fully Stopped / blocked and Spark Control answers,
       * MemAvailable >= model memory (larger of profiles.json mem_gib / models.verified.json) + --headroom-gib (16), and
         >= the measured load peak (profiles.json mem_peak_gib) + --floor-gib when that peak is plausible (at most twice the
         resident size; a larger figure is a measurement artifact of the catalogue builder and is reported, not used),
       * the router holds fewer models than its --models-max (so nothing another person uses is evicted);
     otherwise it records "not probed: <reason>" and moves on;
  3. while a model THIS script asked for is loading or being probed, a watchdog reads MemAvailable four times a second and
     unloads it at once if free memory falls under --floor-gib (12): the Spark is shared, the OOM killer would pick someone else;
  4. runs the battery: native tool round trip, two tools in parallel, JSON-schema output, reasoning presence (and whether
     thinking can be switched off), multi-turn retention, the JSON-action fallback protocol, two concurrent requests;
  5. unloads the model again if this script loaded it (POST /models/unload) and checks that the memory came back.

The router key is read inside this script from --key-file and sent only in the Authorization header: never printed, logged or
put into an argument. SIGTERM / Ctrl-C unload what this script loaded and exit within seconds. Output: a human summary, or with
--json the machine-readable result that `semechka.work.modelcaps.import_probe_results(st, s, path)` imports.

Run it through Spark Control so the job is visible and admitted (the router child holds the model memory, this client ~30 MB):
    spark-run --name work2-probe --mem-gib <model GiB> --max-mem-gib 1 -- python3 work2_probe.py --model X --allow-load --json
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load_proto(path: str | None):
    """semechka/work/proto.py from --proto, next to this script, or from the repository this script lives in."""
    cands = [Path(path).expanduser()] if path else [HERE / "proto.py", HERE.parents[1] / "backend/semechka/work/proto.py"]
    for p in cands:
        if p.is_file():
            spec = importlib.util.spec_from_file_location("work2_proto", p)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    sys.exit("proto.py not found (pass --proto PATH)")


# ---- operator files ---------------------------------------------------------------------------------------------------
def parse_ini(text: str) -> dict[str, dict[str, str]]:
    secs: dict[str, dict[str, str]] = {"": {}}
    cur = ""
    for line in text.splitlines():
        s = line.strip()
        if not s or s[0] in ";#":
            continue
        if s.startswith("[") and s.endswith("]"):
            cur = s[1:-1].strip()
            secs.setdefault(cur, {})
        elif "=" in s:
            k, v = s.split("=", 1)
            secs[cur][k.strip()] = v.strip()
    return secs


def _int(v):
    try:
        n = int(str(v).strip())
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def operator_facts(d: Path) -> dict[str, dict]:
    """router id -> {ctx_size, parallel, mem_gib (measured), mem_peak_gib, mem_source}. No paths are kept."""
    out: dict[str, dict] = {}
    try:
        secs = parse_ini((d / "models.ini").read_text())
    except OSError:
        secs = {}
    glob = secs.get("*", {})
    for sec, kv in secs.items():
        if sec in ("", "*"):
            continue
        merged = {**glob, **kv}
        out[sec] = {"ctx_size": _int(merged.get("ctx-size")), "parallel": _int(merged.get("parallel"))}
    try:
        prof = json.loads((d / "profiles.json").read_text())
    except (OSError, ValueError):
        prof = {}
    for e in (prof.get("models") or {}).values():
        for p in (e.get("profiles") or {}).values():
            if isinstance(p, dict) and p.get("id") and isinstance(p.get("mem_gib"), (int, float)):
                f = out.setdefault(p["id"], {})
                f["mem_gib"], f["mem_peak_gib"], f["mem_source"] = float(p["mem_gib"]), p.get("mem_peak_gib"), "profiles.json"
    try:
        ver = json.loads((d / "models.verified.json").read_text()).get("models") or {}
    except (OSError, ValueError, AttributeError):
        ver = {}
    for k, v in ver.items():
        mib = v.get("loaded_memory_mib") if isinstance(v, dict) else None
        if isinstance(mib, (int, float)) and mib > 0:
            f = out.setdefault(k, {})
            if mib / 1024 > (f.get("mem_gib") or 0):
                f["mem_gib"], f["mem_source"] = round(mib / 1024, 2), "models.verified.json"
    return out


def mem_available_gib() -> float | None:
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 1024 / 1024
    except (OSError, ValueError):
        pass
    return None


def spark_control_status() -> tuple[bool, str]:
    """(ok, short text). ok=False when spark-run is missing, Spark Control is not running, or anything is Fully Stopped."""
    exe = shutil.which("spark-run") or str(Path.home() / ".local/bin/spark-run")
    if not Path(exe).exists():
        return False, "spark-run not found"
    try:
        r = subprocess.run([exe, "--status"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"spark-run --status failed: {type(e).__name__}"
    text = " ".join((r.stdout + " " + r.stderr).split())[:300]
    low = text.lower()
    if r.returncode != 0:
        return False, f"spark-run --status exit {r.returncode}: {text}"
    if "spark control: running" not in low:
        return False, f"Spark Control not reported running: {text}"
    if any(w in low for w in ("fully stopped", "full stop", "blocked", "stall")):
        return False, f"Spark Control reports a stop/block: {text}"
    return True, text


# ---- router client ---------------------------------------------------------------------------------------------------
class Router:
    def __init__(self, base: str, key: str):
        self.base = base.rstrip("/").removesuffix("/v1")
        self._key = key  # never printed

    def _req(self, method: str, path: str, body: dict | None = None, timeout: float = 30):
        req = urllib.request.Request(self.base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + self._key, "Content-Type": "application/json"})
        return urllib.request.urlopen(req, timeout=timeout)

    def get(self, path: str, timeout: float = 15):
        with self._req("GET", path, timeout=timeout) as r:
            return json.loads(r.read())

    def post(self, path: str, body: dict, timeout: float = 30) -> tuple[int, str]:
        try:
            with self._req("POST", path, body, timeout=timeout) as r:
                return r.status, r.read().decode(errors="replace")[:300]
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(errors="replace")[:300]

    def states(self) -> dict[str, dict]:
        out = {}
        for m in self.get("/v1/models").get("data", []):
            st = m.get("status")
            v = st.get("value") if isinstance(st, dict) else st
            out[m["id"]] = {"state": v if v in ("loaded", "loading", "unloaded") else "unloaded",
                            "n_ctx": (m.get("meta") or {}).get("n_ctx") if isinstance(m.get("meta"), dict) else None}
        return out

    def chat_sync(self, model: str, messages, *, tools=None, tool_choice=None, response_format=None, max_tokens=512, thinking=None,
                  parallel_tool_calls=None, timeout: float = 400) -> dict:
        body: dict = {"model": model, "messages": messages, "stream": True, "stream_options": {"include_usage": True},
                      "max_tokens": max_tokens, "temperature": 0}
        if tools:
            body["tools"] = tools
            if tool_choice:
                body["tool_choice"] = tool_choice
            if parallel_tool_calls is not None:
                body["parallel_tool_calls"] = parallel_tool_calls
        if response_format:
            body["response_format"] = response_format
        if isinstance(thinking, bool):  # same switch as Semechka's llama.cpp adapter
            body["chat_template_kwargs"] = ({"reasoning_effort": "low"} if not thinking else {}) if model.startswith("gpt-oss") \
                else {"enable_thinking": thinking}
        out = {"content": "", "reasoning": "", "tool_calls": [], "finish_reason": None, "usage": None, "ttft_s": None,
               "seconds": 0.0, "error": None}
        text, reas, calls = [], [], {}
        t0 = time.monotonic()
        try:
            with self._req("POST", "/v1/chat/completions", body, timeout=timeout) as r:
                for raw in r:
                    line = raw.decode(errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        ch = json.loads(payload)
                    except ValueError:
                        continue
                    if isinstance(ch.get("error"), dict):
                        out["error"] = str(ch["error"].get("message"))[:240]
                        break
                    for c in ch.get("choices") or []:
                        d = c.get("delta") or {}
                        if (d.get("content") or d.get("reasoning_content")) and out["ttft_s"] is None:
                            out["ttft_s"] = round(time.monotonic() - t0, 3)
                        text.append(d.get("content") or "")
                        reas.append(d.get("reasoning_content") or d.get("reasoning") or "")
                        for tc in d.get("tool_calls") or []:
                            slot = calls.setdefault(int(tc.get("index", len(calls))), {"id": None, "name": "", "arguments": ""})
                            fn = tc.get("function") or {}
                            slot["id"] = tc.get("id") or slot["id"]
                            slot["name"] += fn.get("name") or ""
                            slot["arguments"] += fn.get("arguments") or ""
                        if c.get("finish_reason"):
                            out["finish_reason"] = c["finish_reason"]
                    if ch.get("usage"):
                        out["usage"] = {"prompt_tokens": ch["usage"].get("prompt_tokens"),
                                        "completion_tokens": ch["usage"].get("completion_tokens")}
        except urllib.error.HTTPError as e:
            out["error"] = f"HTTP {e.code}: {e.read().decode(errors='replace')[:200]}"
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            out["error"] = f"{type(e).__name__}: {str(e)[:160]}"
        out.update(content="".join(text), reasoning="".join(reas), tool_calls=[calls[i] for i in sorted(calls)],
                   seconds=round(time.monotonic() - t0, 3))
        return out


# ---- one model -------------------------------------------------------------------------------------------------------
class Watchdog(threading.Thread):
    """Unloads the model this script loaded when MemAvailable falls under the floor (checked every 0.25 s)."""

    def __init__(self, router: Router, model: str, floor_gib: float):
        super().__init__(daemon=True)
        self.router, self.model, self.floor = router, model, floor_gib
        self.stop = threading.Event()
        self.tripped: str | None = None
        self.min_seen: float | None = None

    def run(self):
        while not self.stop.wait(0.25):
            g = mem_available_gib()
            if g is None:
                continue
            self.min_seen = g if self.min_seen is None else min(self.min_seen, g)
            if g < self.floor:
                self.tripped = f"MemAvailable fell to {g:.1f} GiB (floor {self.floor:.0f} GiB): unloaded at once"
                self.router.post("/models/unload", {"model": self.model})
                return


LOADED_BY_US: set[str] = set()


def wait_state(router: Router, model: str, want: set[str], timeout: float, wd: Watchdog | None = None) -> str:
    t0 = time.monotonic()
    st = "unloaded"
    while time.monotonic() - t0 < timeout:
        if wd is not None and wd.tripped:
            return "aborted"
        st = router.states().get(model, {}).get("state", "unloaded")
        if st in want:
            return st
        time.sleep(1.0)
    return st


def probe_one(P, router: Router, facts: dict, model: str, args, build: str, max_instances: int | None) -> dict:
    f = facts.get(model) or {}
    rec = {"real_id": model, "ctx_size": f.get("ctx_size"), "parallel": f.get("parallel"), "build": build,
           "fingerprint": P.fingerprint(model, f.get("ctx_size"), f.get("parallel"), build), "probed_at": time.time(),
           "battery": None, "not_probed": None, "memory": {"need_gib": f.get("mem_gib"), "need_source": f.get("mem_source"),
                                                          "profile_peak_gib": f.get("mem_peak_gib")}}
    states = router.states()
    if model not in states:
        rec["not_probed"] = "the router does not list this model"
        return rec
    before = states[model]["state"]
    rec["state_before"] = before
    loaded_by_us = False
    wd = None
    try:
        if before != "loaded":
            if before == "loading":
                rec["not_probed"] = "someone else is loading this model right now"
                return rec
            if not args.allow_load:
                rec["not_probed"] = "not loaded (run with --allow-load to load it for the probe)"
                return rec
            ok, sc = spark_control_status()
            if not ok:
                rec["not_probed"] = f"Spark Control: {sc}"
                return rec
            held = [k for k, v in states.items() if v["state"] in ("loaded", "loading")]
            if max_instances and len(held) >= max_instances:
                rec["not_probed"] = f"the router already holds {len(held)} models (its limit); loading would evict one"
                return rec
            need = f.get("mem_gib")
            avail = mem_available_gib()
            rec["memory"]["available_before_gib"] = round(avail, 2) if avail is not None else None
            if need is None:
                rec["not_probed"] = "memory need unknown (no measurement in profiles.json / models.verified.json)"
                return rec
            if avail is None or avail < need + args.headroom_gib:
                rec["not_probed"] = (f"not probed (memory: {avail:.1f} GiB available, needs {need:.1f} + {args.headroom_gib:.0f} GiB)"
                                     if avail is not None else "MemAvailable unreadable")
                return rec
            peak = f.get("mem_peak_gib")
            if isinstance(peak, (int, float)) and peak > need:
                if peak <= 2 * need:
                    if avail < peak + args.floor_gib:
                        rec["not_probed"] = (f"not probed (memory: {avail:.1f} GiB available; its measured load peak "
                                             f"{peak:.1f} GiB would leave less than {args.floor_gib:.0f} GiB free)")
                        return rec
                else:
                    rec["memory"]["peak_note"] = (f"profiles.json peak {peak:.1f} GiB ignored as implausible "
                                                  f"({peak / need:.1f}x the resident size); the watchdog guards the load")
            wd = Watchdog(router, model, args.floor_gib)
            wd.start()
            code, text = router.post("/models/load", {"model": model})
            if code >= 400 and "already running" not in text:
                rec["not_probed"] = f"load refused: HTTP {code}"
                return rec
            loaded_by_us = True
            LOADED_BY_US.add(model)
            t0 = time.monotonic()
            st = wait_state(router, model, {"loaded"}, 360, wd)
            rec["load_s"] = round(time.monotonic() - t0, 1)
            if st != "loaded":
                rec["not_probed"] = wd.tripped or f"did not load (state {st} after {rec['load_s']} s)"
                return rec
            after = mem_available_gib()
            if avail is not None and after is not None:
                rec["memory"]["measured_load_gib"] = round(avail - after, 2)
        rec["n_ctx"] = router.states().get(model, {}).get("n_ctx")

        async def chat(messages, **kw):
            if wd is not None and wd.tripped:
                return {"error": wd.tripped, "content": "", "reasoning": "", "tool_calls": [], "seconds": 0.0}
            return await asyncio.to_thread(router.chat_sync, model, messages, **kw)
        rec["battery"] = asyncio.run(P.run_battery(chat))
        if wd is not None and wd.tripped:
            rec["aborted"] = wd.tripped
    finally:
        if wd is not None:
            wd.stop.set()
            if wd.min_seen is not None:
                rec["memory"]["min_available_gib"] = round(wd.min_seen, 2)
        if loaded_by_us:
            a0 = mem_available_gib()
            router.post("/models/unload", {"model": model})
            st = wait_state(router, model, {"unloaded"}, 60)
            LOADED_BY_US.discard(model)
            a1 = mem_available_gib()
            rec["loaded_by_probe"] = True
            rec["unloaded_after"] = st == "unloaded"
            if a0 is not None and a1 is not None:
                rec["memory"]["released_gib"] = round(a1 - a0, 2)
        else:
            rec["loaded_by_probe"] = False
    return rec


def _cleanup(router: Router):
    for m in list(LOADED_BY_US):
        router.post("/models/unload", {"model": m}, timeout=10)
        LOADED_BY_US.discard(m)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", action="append", default=[])
    ap.add_argument("--states", action="store_true", help="print the router's model states and exit (read-only)")
    ap.add_argument("--allow-load", action="store_true")
    ap.add_argument("--router", default="http://127.0.0.1:8080")
    ap.add_argument("--key-file", default="~/spark-llm/work.key")
    ap.add_argument("--spark-llm-dir", default="~/spark-llm")
    ap.add_argument("--headroom-gib", type=float, default=16.0)
    ap.add_argument("--floor-gib", type=float, default=12.0)
    ap.add_argument("--proto")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    P = load_proto(args.proto)
    key = Path(args.key_file).expanduser().read_text().strip()
    router = Router(args.router, key)
    del key

    def on_term(signum, frame):  # SIGTERM from spark-run / systemd: unload what we loaded, then exit
        _cleanup(router)
        sys.exit(143)
    signal.signal(signal.SIGTERM, on_term)

    facts = operator_facts(Path(args.spark_llm_dir).expanduser())
    try:
        props = router.get("/props")
    except (urllib.error.URLError, OSError, ValueError) as e:
        print(f"router unreachable: {type(e).__name__}", file=sys.stderr)
        return 2
    build = str(props.get("build_info") or "")
    max_inst = _int(props.get("max_instances"))
    if args.states:
        st = router.states()
        held = sorted(k for k, v in st.items() if v["state"] in ("loaded", "loading"))
        print(json.dumps({"router_build": build, "max_instances": max_inst, "held": held,
                          "states": {k: v["state"] for k, v in sorted(st.items())}}, indent=1))
        return 0
    if not args.model:
        ap.error("--model is required (or --states)")
    results = []
    try:
        for model in args.model:
            rec = probe_one(P, router, facts, model, args, build, max_inst)
            results.append(rec)
            if not args.json:
                summ = (rec.get("battery") or {}).get("summary") or {}
                print(f"{model}: " + (f"NOT PROBED: {rec['not_probed']}" if rec["not_probed"] else json.dumps(summ)), flush=True)
    except KeyboardInterrupt:
        _cleanup(router)
        return 130
    finally:
        _cleanup(router)
    doc = {"generated": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "router_build": build, "battery": P.BATTERY_VERSION,
           "max_instances": max_inst, "results": results}
    text = json.dumps(doc, indent=1, default=str)
    if args.out:
        Path(args.out).expanduser().write_text(text)
    if args.json:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
