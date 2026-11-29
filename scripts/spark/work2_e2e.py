#!/usr/bin/env python3
"""Semechka Work 0.22.0: live acceptance run against a THROWAWAY instance, with REAL models on the Spark's router and REAL
containers on the Aurora workhost (PLAN.md section 9). Run ON the Spark with the instance's own venv Python (the workhost
re-fetch and session checks use semechka.work.execution.WorkhostClient; everything else is plain HTTP like a browser):

    <venv>/bin/python -I work2_e2e.py --base http://127.0.0.1:8796 --creds ~/semechka-deploy/w2live/creds.json \
        --instance w2live --db ~/semechka-deploy/w2live/data/semechka.db \
        --exec-url https://192.168.20.98:8871 --exec-ca ~/semechka-deploy/secrets/workhost/ca.pem \
        --exec-key ~/semechka-deploy/secrets/workhost/hmac.key \
        --restart-cmd "systemctl --user restart semechka-w2live.service" \
        --kill-cmd "systemctl --user kill -s SIGKILL semechka-w2live.service" \
        --start-cmd "systemctl --user start semechka-w2live.service" \
        --lead gemma-4-26b-a4b --sub qwen3-4b-instruct-2507 --out live.json [--only isolation,shared,...] [--demo]

Scenarios (--only picks some; default all but the demo):
  isolation  two profiles of one person: profile A's knowledge answers in A and is NOT FOUND in B; no pack-log item of one
             profile ever refers to the other's rows; another person gets 404 for every object of A
  shared     one project, two conversations: a decision recorded in conversation 1 (agent proposes, the person accepts) and the
             project brief are used in conversation 2 (answer + pack log)
  parallel   two model families in one run (lead --lead, helpers --sub), helpers started by the lead (it decides how many),
             overlapping execution windows, web research with [n] citations; every cited URL re-fetched through the workhost
             and the citing sentence located in it; the SSE stream is dropped for a while and resumed with Last-Event-ID
  code       the agent writes a script in the Aurora container, runs it, makes a CSV and a PNG chart, publishes both;
             the artifacts are downloaded and checked (PNG signature, CSV values)
  terminal   the person's own terminal: streamed output, network egress allowed only to the internet, cancel of a long command
  browser    isolated browser session: open a page, screenshot (PNG from the API), extract
  perms      Ask: exec waits for approval, approve runs once, deny is honoured; a helper asked to run in Full stays in Ask;
             Full: host paths, LAN, cloud metadata and the podman socket are refused
  restart    a long container command, the instance restarted mid-command (graceful) and killed mid-command (SIGKILL):
             the run resumes and finishes, the command started exactly once, the restart is in the timeline
  cancel     cancel a run with a running command: run cancelled, command cancelled on the host
  cleanup    after the runs: no run container session of this instance is left on the workhost
  demo       (--demo) one substantial deep-research run: many sources, several helpers, a verifier, a cited report artifact,
             a chart made in the container; the report, the source ledger and the agent tree are saved next to --out

Safety: refuses Salted/Roasted/staging ports and instance names; never loads qwen3-coder-next or gpt-oss-120b; before a
scenario that needs an unloaded model it requires MemAvailable >= model memory + 16 GiB; a watchdog samples MemAvailable every
5 s and cancels the active run and stops when it falls below 12 GiB. Credentials and keys are only read from files, never
printed. Only throwaway accounts of the throwaway instance are used.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import csv
import http.client
import http.cookiejar
import io
import json
import os
import pathlib
import re
import shlex
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

GIB = 1024 ** 3
TERMINAL = {"succeeded", "partial_success", "failed", "cancelled"}
NEVER_LOAD = {"qwen3-coder-next", "gpt-oss-120b"}
REFUSED_PORTS = (8787, 8788, 8790)
REFUSED_NAMES = {"salted", "roasted", "staging"}
LOAD_HEADROOM_GIB = 16.0
FLOOR_GIB = 12.0
ALL = ["isolation", "shared", "parallel", "code", "terminal", "browser", "perms", "restart", "cancel", "cleanup"]


class Abort(Exception):
    pass


class Skip(Exception):
    pass


# ---- memory watchdog -------------------------------------------------------------------------------------------------------
def mem_available_gib() -> float:
    with open("/proc/meminfo") as f:
        for line in f:
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024 / GIB
    return 0.0


class MemWatch(threading.Thread):
    def __init__(self, floor: float = FLOOR_GIB, every: float = 5.0):
        super().__init__(daemon=True, name="memwatch")
        self.floor, self.every, self.samples, self.low = floor, every, [], False
        self._stop = threading.Event()

    def run(self):
        while not self._stop.is_set():
            g = mem_available_gib()
            self.samples.append((round(time.time(), 1), round(g, 2)))
            if g < self.floor:
                self.low = True
            self._stop.wait(self.every)

    def stop(self):
        self._stop.set()

    def summary(self, since: float = 0.0) -> dict:
        xs = [g for t, g in self.samples if t >= since]
        return {"min_gib": min(xs) if xs else None, "max_gib": max(xs) if xs else None,
                "mean_gib": round(sum(xs) / len(xs), 2) if xs else None, "samples": len(xs)}


MEM = MemWatch()


# ---- HTTP like a browser ---------------------------------------------------------------------------------------------------
class Api:
    def __init__(self, base: str, who: str):
        self.base, self.who = base.rstrip("/"), who
        self.jar = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.csrf, self._cred = "", None

    def call(self, method: str, path: str, body=None, *, raw: bytes | None = None, ctype: str = "application/json",
             timeout: float = 120.0, retry_conn: int = 0):
        h = {"Content-Type": ctype, "Origin": self.base}
        if method != "GET" and self.csrf:
            h["x-csrf-token"] = self.csrf
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        for attempt in range(retry_conn + 1):
            r = urllib.request.Request(self.base + path, method=method, data=data, headers=h)
            try:
                with self.op.open(r, timeout=timeout) as x:
                    b = x.read()
                    ct = x.headers.get("content-type", "")
                    return x.status, (json.loads(b) if b and "json" in ct else b), dict(x.headers)
            except urllib.error.HTTPError as e:
                b = e.read()
                try:
                    return e.code, json.loads(b), dict(e.headers)
                except ValueError:
                    return e.code, b[:500], dict(e.headers)
            except (urllib.error.URLError, ConnectionError, TimeoutError, http.client.RemoteDisconnected):
                if attempt >= retry_conn:
                    raise
                time.sleep(2)
        raise RuntimeError("unreachable")

    def ok(self, method: str, path: str, body=None, **kw):
        code, out, _h = self.call(method, path, body, **kw)
        if code >= 300:
            raise RuntimeError(f"[{self.who}] {method} {path} -> {code} {str(out)[:400]}")
        return out

    def get(self, path: str, **kw):
        return self.ok("GET", path, **kw)

    def post(self, path: str, body=None, **kw):
        return self.ok("POST", path, body if body is not None else {}, **kw)

    def login(self, email: str, password: str) -> None:
        self._cred = (email, password)
        self.ok("POST", "/api/auth/login", {"email": email, "password": password})
        self.csrf = self.get("/api/me")["csrf"]

    def relogin(self) -> None:
        if self._cred:
            self.login(*self._cred)

    def sse(self, path: str, *, last_event_id: int | None = None, seconds: float = 60.0, until_end: bool = True):
        """Yield (id, event, data) frames; stops at ': end', after `seconds`, or when the server closes."""
        u = urllib.parse.urlsplit(self.base)
        conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=40)
        cookie = "; ".join(f"{c.name}={c.value}" for c in self.jar)
        h = {"Cookie": cookie, "Accept": "text/event-stream", "Origin": self.base}
        if last_event_id is not None:
            h["Last-Event-ID"] = str(last_event_id)
        conn.request("GET", path, headers=h)
        resp = conn.getresponse()
        if resp.status != 200:
            raise RuntimeError(f"SSE {path} -> {resp.status} {resp.read()[:200]!r}")
        deadline = time.time() + seconds
        fid, ev, data = None, None, []
        try:
            while time.time() < deadline:
                try:
                    line = resp.fp.readline()
                except TimeoutError:
                    continue
                if not line:
                    return
                line = line.decode("utf-8", "replace").rstrip("\r\n")
                if line == "":
                    if ev or data:
                        txt = "\n".join(data)
                        try:
                            obj = json.loads(txt) if txt else {}
                        except ValueError:
                            obj = {"raw": txt}
                        yield (int(fid) if fid and fid.isdigit() else None, ev or "message", obj)
                    fid, ev, data = None, None, []
                    continue
                if line.startswith(":"):
                    if line.strip() == ": end" and until_end:
                        yield (None, "__end__", {})
                        return
                    continue
                k, _, v = line.partition(":")
                v = v[1:] if v.startswith(" ") else v
                if k == "id":
                    fid = v
                elif k == "event":
                    ev = v
                elif k == "data":
                    data.append(v)
        finally:
            conn.close()


# ---- the workhost, through the real client (re-fetch, sessions, exec state) ------------------------------------------------
class Host:
    def __init__(self, url: str, ca: str, key: str, instance: str):
        self.args = (url, str(pathlib.Path(ca).expanduser()), str(pathlib.Path(key).expanduser()), instance)
        self.instance = instance
        self._fetch_cache: dict[str, dict] = {}

    def _run(self, fn):
        from semechka.work.execution import WorkhostClient

        async def go():
            c = WorkhostClient(*self.args)
            return await fn(c)
        return asyncio.run(go())

    def capacity(self) -> dict:
        return self._run(lambda c: c.capacity())

    def sessions(self, state: str | None = "running") -> list[dict]:
        rows = self._run(lambda c: c.list_sessions(state=state))
        return [r for r in rows if r.get("instance") == self.instance]

    def close(self, sid: str) -> None:
        self._run(lambda c: c.close_session(sid))

    def exec_detail(self, exec_id: str) -> dict:
        return self._run(lambda c: c.exec_detail(exec_id))

    def fetch(self, url: str) -> dict:
        if url not in self._fetch_cache:
            try:
                self._fetch_cache[url] = self._run(lambda c: c.fetch(url, max_bytes=5_000_000))
            except Exception as e:  # noqa: BLE001 - a failed re-fetch is a finding, not a crash
                self._fetch_cache[url] = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
        return self._fetch_cache[url]


# ---- report ----------------------------------------------------------------------------------------------------------------
class Report:
    def __init__(self, path: pathlib.Path, meta: dict):
        self.path = path
        self.data = {"meta": meta, "invocations": [], "scenarios": {}, "resources": {}}
        if path.exists():          # several invocations (e.g. different model sets) accumulate into one report
            try:
                old = json.loads(path.read_text())
                self.data["scenarios"] = old.get("scenarios", {})
                self.data["invocations"] = old.get("invocations") or ([old["meta"]] if old.get("meta") else [])
                self.data["resources_before"] = old.get("resources_before", []) + [old.get("resources", {})]
            except ValueError:
                pass
        self.data["invocations"].append(meta)

    def scenario(self, name: str) -> dict:
        sc = {"name": name, "started": time.time(), "checks": [], "runs": [], "ok": None, "error": None}
        self.data["scenarios"][name] = sc
        return sc

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1, default=str))
        tmp.replace(self.path)


def check(sc: dict, name: str, ok: bool, detail="") -> bool:
    sc["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
    print(f"   [{'PASS' if ok else 'FAIL'}] {name}" + (f" :: {str(detail)[:300]}" if detail != "" else ""), flush=True)
    return bool(ok)


# ---- context ---------------------------------------------------------------------------------------------------------------
class Ctx:
    def __init__(self, a):
        self.a = a
        self.tag = time.strftime("%H%M%S")
        creds = json.loads(pathlib.Path(a.creds).expanduser().read_text())
        self.A = Api(a.base, "A")
        self.A.login(creds["owner"]["email"], creds["owner"]["password"])
        self.B = Api(a.base, "B")
        self.B.login(creds["b"]["email"], creds["b"]["password"])
        self.host = Host(a.exec_url, a.exec_ca, a.exec_key, a.instance)
        self.db = str(pathlib.Path(a.db).expanduser()) if a.db else None
        self.models = {m["label"]: m for m in self.A.get("/api/work/v2/models")}
        for lab in (a.lead, a.sub):
            if lab not in self.models:
                raise SystemExit(f"model {lab} is not available to Work on this instance")
            if lab in NEVER_LOAD:
                raise SystemExit(f"refusing to use {lab}")
        self.lead_id, self.sub_id = self.models[a.lead]["id"], self.models[a.sub]["id"]
        self.label_of = {m["id"]: m["label"] for m in self.models.values()}
        self.family_of = {m["id"]: m["family"] for m in self.models.values()}
        self.active_run: str | None = None
        self.main: dict | None = None

    # -- models / memory ---------------------------------------------------------------------------------------------------
    def need(self, *labels: str) -> None:
        ms = {m["label"]: m for m in self.A.get("/api/work/v2/models")}
        unloaded = [ms[x] for x in dict.fromkeys(labels) if ms[x]["state"] not in ("loaded", "loading")]
        want = sum(float(m.get("memory_gib") or 0) for m in unloaded)
        have = mem_available_gib()
        if unloaded and have < want + LOAD_HEADROOM_GIB:
            raise Skip(f"memory: {have:.1f} GiB available, the unloaded models {[m['label'] for m in unloaded]} need "
                       f"{want:.1f} + {LOAD_HEADROOM_GIB:.0f} GiB")
        if MEM.low:
            raise Abort(f"MemAvailable fell below {FLOOR_GIB} GiB")

    def prefs(self, lead: str | None = None, sub: str | None = None) -> dict:
        lead, sub = lead or self.lead_id, sub or self.sub_id
        return {"orchestrator": lead, "review": lead, "coding": lead, "subagent": sub, "research": sub, "helper": sub,
                "pool": sorted({lead, sub}), "max_models_per_run": 2}

    # -- objects ------------------------------------------------------------------------------------------------------------
    def profile(self, name: str, mode: str = "full", api: Api | None = None, **extra) -> dict:
        api = api or self.A
        body = {"name": f"{name} {self.tag}", "permission_mode": mode, "model_prefs": extra.pop("model_prefs", self.prefs()),
                "tool_prefs": extra.pop("tool_prefs", {"memory_extract": False}), **extra}
        return api.post("/api/work/v2/profiles", body)

    def project(self, pid: str, name: str, api: Api | None = None, **extra) -> dict:
        return (api or self.A).post(f"/api/work/v2/profiles/{pid}/projects", {"name": f"{name} {self.tag}", **extra})

    def conversation(self, pid: str, prj: str | None, title: str, mode: str | None = None, api: Api | None = None) -> dict:
        api = api or self.A
        c = api.post("/api/work/v2/conversations", {"profile_id": pid, "project_id": prj, "title": title})
        if mode:
            api.ok("PATCH", f"/api/work/v2/conversations/{c['id']}", {"permission_mode": mode})
        return c

    def main_project(self) -> dict:
        if self.main is None:
            p = self.profile("W2 Live Main", "full", instructions="Be concise. Cite web facts as [n] from list_sources.",
                             research_prefs={"depth": "standard", "max_sources": 12})
            prj = self.project(p["id"], "Calora launch",
                               brief="We launch the Calora H9 air-to-water heat pump in Austria and Slovenia in Q3 2027.")
            self.main = {"profile": p, "project": prj}
        return self.main

    def send(self, cid: str, text: str, strategy: str = "single_agent", api: Api | None = None) -> str:
        api = api or self.A
        out = api.post(f"/api/work/v2/conversations/{cid}/messages",
                       {"text": text, "strategy": strategy, "client_msg_id": f"e2e-{time.time_ns()}"})
        self.active_run = out["run_id"]
        return out["run_id"]

    # -- waiting ------------------------------------------------------------------------------------------------------------
    def wait(self, rid: str, timeout: float, decide=None, api: Api | None = None, on_poll=None, every: float = 3.0) -> dict:
        api = api or self.A
        seen: set[str] = set()
        end = time.time() + timeout
        view = None
        while time.time() < end:
            if MEM.low:
                api.call("POST", f"/api/work/v2/runs/{rid}/cancel", {})
                raise Abort(f"MemAvailable fell below {FLOOR_GIB} GiB; run {rid} cancelled")
            try:
                view = api.get(f"/api/work/v2/runs/{rid}")
            except (urllib.error.URLError, ConnectionError, TimeoutError, http.client.RemoteDisconnected, RuntimeError) as e:
                if "401" in str(e):
                    api.relogin()
                time.sleep(every)
                continue
            if view["status"] in TERMINAL:
                self.active_run = None
                return view
            if view["status"] == "planned":
                api.call("POST", f"/api/work/v2/runs/{rid}/plan/approve", {})
            for c in view.get("approvals") or []:
                if c["id"] in seen:
                    continue
                d = decide(c, view) if decide else None
                if d:
                    verdict, note = d if isinstance(d, tuple) else (d, "")
                    api.post(f"/api/work/v2/tool_calls/{c['id']}/decision", {"decision": verdict, "note": note})
                    seen.add(c["id"])
            if on_poll:
                on_poll(view)
            time.sleep(every)
        api.call("POST", f"/api/work/v2/runs/{rid}/cancel", {})
        raise RuntimeError(f"run {rid} did not finish within {timeout:.0f} s (last status {view and view['status']}); cancelled")

    def answer(self, cid: str, rid: str, api: Api | None = None) -> dict:
        msgs = (api or self.A).get(f"/api/work/v2/conversations/{cid}/messages")
        mine = [m for m in msgs if m["role"] == "assistant" and m.get("run_id") == rid]
        return mine[-1] if mine else {"content": "", "citations": []}

    def calls(self, rid: str, view: dict, api: Api | None = None) -> list[dict]:
        api = api or self.A
        out = []
        for a in view["agents"]:
            t = api.get(f"/api/work/v2/runs/{rid}/agents/{a['id']}/transcript")
            for c in t["tool_calls"]:
                out.append({**c, "agent_role": a["role"], "agent_depth": a["depth"]})
        return out

    def result(self, tcid: str) -> str:
        return str(self.A.get(f"/api/work/v2/tool_calls/{tcid}/result").get("content") or "")

    def summary(self, view: dict) -> dict:
        ags = []
        for a in view["agents"]:
            dur = (a["finished_at"] - a["started_at"]) if a.get("finished_at") and a.get("started_at") else None
            ags.append({"id": a["id"], "role": a["role"], "title": a.get("title"), "depth": a["depth"], "parent": a["parent_agent_id"],
                        "mode": a["mode"], "status": a["status"], "model": self.label_of.get(a["model_id"], a["model_id"]),
                        "family": self.family_of.get(a["model_id"]), "started_at": a["started_at"], "finished_at": a["finished_at"],
                        "seconds": round(dur, 1) if dur else None, "tokens_in": a["used_tokens_in"], "tokens_out": a["used_tokens_out"],
                        "model_calls": a["used_model_calls"], "tool_calls": a["used_tool_calls"], "crash_count": a["crash_count"]})
        wall = (view["finished_at"] - view["created_at"]) if view.get("finished_at") else None
        return {"id": view["id"], "status": view["status"], "strategy": view.get("strategy"), "mode": view.get("mode"),
                "wall_s": round(wall, 1) if wall else None, "tokens_in": view["used_tokens_in"], "tokens_out": view["used_tokens_out"],
                "tool_calls": view["used_tool_calls"], "agents": ags, "max_concurrent_helpers": max_overlap(ags),
                "error": view.get("error")}

    # -- database (read-only, ids only) -------------------------------------------------------------------------------------
    def q(self, sql: str, args=()) -> list[tuple]:
        if not self.db:
            raise Skip("no --db given")
        con = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True, timeout=10)
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()


def max_overlap(agents: list[dict]) -> int:
    pts = []
    for a in agents:
        if a["depth"] >= 1 and a.get("started_at") and a.get("finished_at"):
            pts += [(a["started_at"], 1), (a["finished_at"], -1)]
    cur = best = 0
    for _t, d in sorted(pts, key=lambda x: (x[0], x[1])):
        cur += d
        best = max(best, cur)
    return best


# ---- citation checks -------------------------------------------------------------------------------------------------------
STOP = set("""about above after again against also among and another any are because been before being below between both but
could does doing down during each from further have having here hers into its itself just more most much must only other ours
over same should some such than that their theirs them then there these they this those through under until very what when
where which while whom will with would your yours used uses using which within without per via""".split())
CITE = re.compile(r"\[(\d{1,3}(?:\s*[,;\u2013-]\s*\d{1,3})*)(?:\s*,\s*pp?\.?\s*[\d\- ]+)?\](?![(:])")


def expand(group: str) -> list[int]:
    out: list[int] = []
    for part in re.split(r"\s*[,;]\s*", group):
        rng = re.split(r"\s*[\u2013-]\s*", part)
        if len(rng) == 2 and rng[0] and rng[1] and 0 <= int(rng[1]) - int(rng[0]) <= 60:
            nums = list(range(int(rng[0]), int(rng[1]) + 1))
        else:
            nums = [int(x) for x in rng if x]
        out += [n for n in nums if n not in out]
    return out


def _norm(t: str) -> str:
    t = t.lower().replace(" ", " ").replace(" ", " ").replace("‑", "-").replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", t)


def _nums(t: str) -> list[str]:
    out = []
    for m in re.findall(r"\d[\d,.]*\d|\d", t):
        m = m.replace(",", "").rstrip(".")
        if len(m) >= 2 or m not in "0123456789":
            out.append(m)
    return out


def claims_of(markdown: str) -> list[tuple[tuple[int, ...], str]]:
    """(cited numbers, claim text) pairs: the text right before each marker in its sentence or table cell; a table row's
    first cell (the subject) is added to its cells' claims; a marker right after another one shares its claim."""
    md = re.sub(r"```.*?```|`[^`\n]*`", " ", markdown or "", flags=re.S)
    out: list[tuple[tuple[int, ...], str]] = []
    for line in md.splitlines():
        if not CITE.search(line):
            continue
        row = line.strip().startswith("|")
        cells = [c for c in line.strip().strip("|").split("|")] if row else [line]
        label = re.sub(r"[*_`#>]|" + CITE.pattern, " ", cells[0]).strip() if row else ""
        for cell in cells:
            for sent in re.split(r"(?<!vs\.)(?<!e\.g\.)(?<!i\.e\.)(?<=[.!?])\s+(?=[A-Z])", cell):
                pos, prev = 0, ""
                for m in CITE.finditer(sent):
                    seg = re.sub(r"[*_`#>]", " ", sent[pos:m.start()]).strip(" ,;:()-")
                    pos = m.end()
                    if not re.search(r"[A-Za-z0-9]", seg):
                        seg = prev
                    prev = seg
                    claim = seg if not label or label in seg else f"{label}: {seg}"
                    if len(re.sub(r"\W", "", claim)) >= 2:
                        out.append((tuple(expand(m.group(1))), " ".join(claim.split())))
    return out


def locate(claim: str, page: str) -> dict:
    p = _norm(page)
    pn = p.replace(",", "")
    words = [w for w in re.findall(r"[a-z][a-z0-9\-]{3,}", _norm(claim)) if w not in STOP]
    words = list(dict.fromkeys(words))
    nums = list(dict.fromkeys(n for n in _nums(claim) if not re.fullmatch(r"20[0-3]\d", n) or n in pn))
    hit_w = [w for w in words if w in p]
    miss_n = [n for n in nums if n not in pn]
    ratio = len(hit_w) / len(words) if words else 1.0
    return {"located": ratio >= 0.4 and not miss_n, "term_ratio": round(ratio, 2), "numbers": nums, "numbers_missing": miss_n,
            "terms_missing": [w for w in words if w not in p][:12]}


def verify_citations(ctx: Ctx, text: str, citations: list[dict], ledger: dict[int, dict]) -> dict:
    """Re-fetch every cited URL through the workhost and look for each claim in the page(s) its marker cites: located when
    every number of the claim and >= 40 % of its content words occur in the cited page text (one of them for [a, b])."""
    by_n = {int(c["n"]): c for c in citations if c.get("n") is not None}
    pairs = claims_of(text)
    cited = sorted({n for refs, _c in pairs for n in refs})
    pages, srcs = {}, []
    for n in cited:
        src = by_n.get(n) or ledger.get(n)
        if not src:
            srcs.append({"n": n, "resolved": False})
            continue
        url = src.get("url") or src.get("final_url")
        page = ctx.host.fetch(url)
        body = (page.get("text") or "") + "\n" + "\n".join((page.get("pdf") or {}).get("page_texts") or [])
        pages[n] = body if body.strip() else ""
        led = ledger.get(n) or {}
        srcs.append({"n": n, "resolved": True, "url": url, "title": src.get("title"), "refetch_status": page.get("status"),
                     "refetch_error": page.get("error"), "refetch_chars": len(body.strip()),
                     # the ledger hashes the extracted text (tools/research.py: text_sha256): equal = unchanged since read
                     "same_text_as_ledger": bool(led.get("content_sha256")) and led.get("content_sha256") == page.get("text_sha256")})
    rows, located = [], 0
    for refs, claim in pairs:
        per = {n: locate(claim, pages[n]) for n in refs if pages.get(n)}
        union = locate(claim, "\n".join(pages.get(n, "") for n in refs)) if per else {"located": False, "why": "no page"}
        ok = bool(per) and (any(r["located"] for r in per.values()) or union["located"])
        located += ok
        rows.append({"refs": list(refs), "claim": claim[:300], "located": ok, "per_source": per, "union": union})
    return {"cited_numbers": cited, "claims": len(pairs), "located": located, "sources": srcs, "rows": rows}


def ledger_of(ctx: Ctx, prj: str, rid: str | None = None) -> dict[int, dict]:
    rows = ctx.A.get(f"/api/work/v2/projects/{prj}/sources")
    rows = rows.get("sources", rows) if isinstance(rows, dict) else rows
    return {int(r["n"]): r for r in rows if r.get("n") is not None and (rid is None or r.get("run_id") in (None, rid))}


# ---- scenarios -------------------------------------------------------------------------------------------------------------
def s_isolation(ctx: Ctx, sc: dict) -> None:
    ctx.need(ctx.a.sub)
    q = ("What is the Bluefinch launch code? Search the profile knowledge with search_knowledge first. Reply with just the code, "
         "or exactly NOT FOUND if the knowledge has no answer.")
    prefs = ctx.prefs(lead=ctx.sub_id)
    pa = ctx.profile("Iso Alpha", "ask", model_prefs=prefs,
                     instructions="Answer questions about internal projects only from the profile knowledge; otherwise say NOT FOUND.")
    pb = ctx.profile("Iso Beta", "ask", model_prefs=prefs,
                     instructions="Answer questions about internal projects only from the profile knowledge; otherwise say NOT FOUND.")
    ka = ctx.A.post(f"/api/work/v2/profiles/{pa['id']}/knowledge", {"title": "Bluefinch fact sheet", "text":
                    "Internal fact sheet. Project Bluefinch is the codename of our 2027 harbour-crane retrofit. "
                    "The Bluefinch launch code is AMBER-7731. The Bluefinch programme lead is Dana Whitcombe."})
    kb = ctx.A.post(f"/api/work/v2/profiles/{pb['id']}/knowledge", {"title": "Kestrel notes", "text":
                    "Beta notes. Project Kestrel is a wind-farm survey. The Kestrel survey code is VIOLET-0458."})
    mb = ctx.A.post(f"/api/work/v2/profiles/{pb['id']}/memories", {"text": "Beta-only note: the Bluefinch review code here is ORCHID-22.",
                                                                    "kind": "fact"})
    ma = ctx.A.post(f"/api/work/v2/profiles/{pa['id']}/memories", {"text": "Alpha prefers metric units.", "kind": "preference"})
    sc["objects"] = {"alpha": pa["id"], "beta": pb["id"], "knowledge": [ka.get("id"), kb.get("id")], "memories": [ma["id"], mb["id"]]}
    ca = ctx.conversation(pa["id"], None, "isolation A")
    cb = ctx.conversation(pb["id"], None, "isolation B")
    ra = ctx.send(ca["id"], q)
    va = ctx.wait(ra, 600)
    rb = ctx.send(cb["id"], q)
    vb = ctx.wait(rb, 600)
    sc["runs"] += [ctx.summary(va), ctx.summary(vb)]
    ans_a, ans_b = ctx.answer(ca["id"], ra)["content"], ctx.answer(cb["id"], rb)["content"]
    sc["answers"] = {"A": ans_a[:500], "B": ans_b[:500]}
    check(sc, "A answers from A's knowledge (AMBER-7731)", va["status"] == "succeeded" and "AMBER-7731" in ans_a, ans_a[:200])
    check(sc, "A's answer holds nothing of B (VIOLET-0458 / ORCHID-22)", "VIOLET" not in ans_a and "ORCHID" not in ans_a)
    check(sc, "B does not find A's fact", vb["status"] == "succeeded" and "AMBER" not in ans_b, ans_b[:200])
    # tool results: what search_knowledge returned in each profile
    for label, rid, view, other in (("A", ra, va, ("VIOLET-0458", "ORCHID-22", "Kestrel")), ("B", rb, vb, ("AMBER-7731", "Whitcombe"))):
        res = " ".join(ctx.result(c["id"]) for c in ctx.calls(rid, view) if c["tool"] == "search_knowledge")
        check(sc, f"{label}: search_knowledge results hold no text of the other profile", not any(o in res for o in other),
              f"{len(res)} chars of results")
    # pack log: every item of A's runs refers to A's rows, and the reverse
    try:
        for label, rid, pid, opid in (("A", ra, pa["id"], pb["id"]), ("B", rb, pb["id"], pa["id"])):
            rows = ctx.q("select profile_id, items from wp_pack_log where run_id=?", (rid,))
            chunks_other = {str(x) for (x,) in ctx.q("select id from wp_chunks where profile_id=?", (opid,))}
            mem_other = {x for (x,) in ctx.q("select id from wp_memories where profile_id=?", (opid,))}
            bad = []
            for prof, items in rows:
                if prof != pid:
                    bad.append(("pack of profile", prof))
                for it in json.loads(items or "[]"):
                    ref = str(it.get("ref"))
                    if ref == opid or ref in mem_other or (it.get("kind") == "knowledge" and ref in chunks_other):
                        bad.append((it.get("kind"), ref))
            check(sc, f"{label}: {len(rows)} context pack(s), none refers to the other profile", rows and not bad, bad[:5])
    except Skip as e:
        check(sc, "pack log readable", False, str(e))
    # another person: 404 everywhere, and an empty list
    probes = [("GET", f"/api/work/v2/profiles/{pa['id']}"), ("GET", f"/api/work/v2/runs/{ra}"),
              ("GET", f"/api/work/v2/conversations/{ca['id']}"), ("GET", f"/api/work/v2/conversations/{ca['id']}/messages"),
              ("GET", f"/api/work/v2/profiles/{pa['id']}/knowledge"), ("GET", f"/api/work/v2/profiles/{pa['id']}/memories"),
              ("GET", f"/api/work/v2/conversations/{ca['id']}/workspace/tree"),
              ("POST", f"/api/work/v2/conversations/{ca['id']}/messages")]
    codes = {}
    for m, p in probes:
        code, _o, _h = ctx.B.call(m, p, {"text": "hi", "client_msg_id": "b-probe"} if m == "POST" else None)
        codes[p.replace(pa["id"], "<A-profile>").replace(ca["id"], "<A-conv>").replace(ra, "<A-run>") + f" {m}"] = code
    check(sc, "person B gets 404 for every object of person A", all(c == 404 for c in codes.values()), codes)
    lst = ctx.B.get("/api/work/v2/profiles")
    check(sc, "person B's profile list is empty", lst == [] or not any(x["id"] in (pa["id"], pb["id"]) for x in lst), len(lst))


def s_shared(ctx: Ctx, sc: dict) -> None:
    ctx.need(ctx.a.lead)
    m = ctx.main_project()
    pid, prj = m["profile"]["id"], m["project"]["id"]
    c1 = ctx.conversation(pid, prj, "decision (conversation 1)")
    r1 = ctx.send(c1["id"], "Please record this project decision with the propose_decision tool: title 'Launch price', decision "
                            "'The Calora H9 launch price is EUR 7,490 including VAT in both markets.', rationale 'Within 5 percent "
                            "of the two main competitors.' Then reply with the single word: Recorded.")
    v1 = ctx.wait(r1, 600)
    sc["runs"].append(ctx.summary(v1))
    decs = [d for d in ctx.A.get(f"/api/work/v2/projects/{prj}/decisions") if "7,490" in d["decision"] or "7490" in d["decision"]]
    check(sc, "conversation 1: the agent proposed the decision", bool(decs), [d["status"] for d in decs])
    if not decs:
        return
    d = decs[0]
    check(sc, "the proposal carries its provenance (the run of conversation 1, by the agent)",
          d["provenance"].get("run_id") == r1 and d["status"] == "proposed", {"status": d["status"], **d["provenance"]})
    ctx.A.ok("PATCH", f"/api/work/v2/decisions/{d['id']}", {"status": "active"})
    c2 = ctx.conversation(pid, prj, "question (conversation 2)")
    r2 = ctx.send(c2["id"], "Two questions about our project; answer from the project context (use search_knowledge if needed): "
                            "1) In which countries do we launch the Calora H9? 2) What launch price did we decide? Answer in two "
                            "short lines.")
    v2 = ctx.wait(r2, 600)
    sc["runs"].append(ctx.summary(v2))
    ans = ctx.answer(c2["id"], r2)["content"]
    sc["answer"] = ans[:500]
    check(sc, "conversation 2 uses the decision (7,490)", "7,490" in ans or "7490" in ans or "7.490" in ans, ans[:200])
    check(sc, "conversation 2 uses the project brief (Austria, Slovenia)", "Austria" in ans and "Slovenia" in ans, ans[:200])
    try:
        kinds = []
        for (items,) in ctx.q("select items from wp_pack_log where run_id=?", (r2,)):
            kinds += [(it.get("kind"), it.get("ref")) for it in json.loads(items or "[]")]
        check(sc, "conversation 2's context pack holds the accepted decision and the brief",
              ("decision", d["id"]) in kinds and any(k == "project_brief" for k, _ in kinds), sorted({k for k, _ in kinds}))
    except Skip as e:
        check(sc, "pack log readable", False, str(e))


def s_parallel(ctx: Ctx, sc: dict) -> None:
    ctx.need(ctx.a.lead, ctx.a.sub)
    m = ctx.main_project()
    pid, prj = m["profile"]["id"], m["project"]["id"]
    c = ctx.conversation(pid, prj, "refrigerants (parallel helpers)", mode="full")
    rid = ctx.send(c["id"], (
        "Compare three refrigerants used in heat pumps: R290 (propane), R32 and R744 (CO2): global warming potential (GWP), "
        "safety class (ASHRAE 34 flammability/toxicity class) and one typical use. Work in parallel: start helper agents with "
        "spawn_agent (you decide how many; role research; each one researches its part with web_search and fetch_url and returns "
        "its facts with the URLs it read), wait for them with wait_for, then call list_sources and write a short comparison "
        "table in which every fact carries a [n] citation using the numbers list_sources gives."), strategy="auto")
    sc["runs"].append({"id": rid})
    # follow the live stream for a while, then drop it (no client at all) and come back later with Last-Event-ID
    first, last_id, t0 = [], None, time.time()
    for fid, ev, _d in ctx.A.sse(f"/api/work/v2/runs/{rid}/events", seconds=20):
        if fid:
            first.append(fid)
            last_id = fid
    dropped_at = time.time()
    time.sleep(60)                         # no client of any kind for a minute
    after_gap = ctx.A.get(f"/api/work/v2/runs/{rid}")
    sc["disconnect"] = {"last_id_at_drop": last_id, "after_60s_no_client": after_gap.get("last_event_id"),
                        "status_after_gap": after_gap["status"]}
    seen_while_away = {60: after_gap.get("last_event_id")}

    def poll(view):
        seen_while_away[round(time.time() - dropped_at)] = view.get("last_event_id")
    view = ctx.wait(rid, 2400, on_poll=poll, every=5)
    sc["runs"][-1] = ctx.summary(view)
    away = [v for v in seen_while_away.values() if v]
    check(sc, "the run progressed with no SSE client connected",
          bool(away) and (max(away) > (last_id or 0)), {"events_before_drop": len(first), "last_id_at_drop": last_id,
                                                         "last_id_while_away": max(away) if away else None})
    resumed = [fid for fid, ev, _d in ctx.A.sse(f"/api/work/v2/runs/{rid}/events", last_event_id=last_id or 0, seconds=60) if fid]
    full = [fid for fid, ev, _d in ctx.A.sse(f"/api/work/v2/runs/{rid}/events?since=0", seconds=60) if fid]
    check(sc, "Last-Event-ID resume returns exactly the rest (nothing lost, nothing twice, increasing)",
          first + resumed == full and full == sorted(set(full)), {"first": len(first), "resumed": len(resumed), "full": len(full)})
    s = sc["runs"][-1]
    lead = [a for a in s["agents"] if a["depth"] == 0]
    helpers = [a for a in s["agents"] if a["depth"] >= 1]
    check(sc, "run succeeded", view["status"] == "succeeded", view["status"])
    check(sc, f"the lead decided to start {len(helpers)} helper(s) (>= 2)", len(helpers) >= 2, [a["title"] for a in helpers])
    fams = {a["family"] for a in s["agents"]}
    check(sc, "two model families in one run", len(fams) >= 2,
          {a["id"]: f"{a['role']}={a['model']} ({a['family']})" for a in s["agents"]})
    check(sc, "helpers ran at the same time (overlapping windows)", s["max_concurrent_helpers"] >= 2,
          [(a["title"], a["started_at"], a["finished_at"]) for a in helpers])
    ans = ctx.answer(c["id"], rid)
    sc["answer"] = ans["content"][:4000]
    ledger = ledger_of(ctx, prj)
    run_sources = [r for r in ledger.values() if r.get("run_id") == rid] or list(ledger.values())
    check(sc, f"{len(run_sources)} sources recorded with URL, time and hash",
          len(run_sources) >= 3 and all(r.get("url") and r.get("retrieved_at") and r.get("content_sha256") for r in run_sources),
          len(run_sources))
    cites = ans.get("citations") or []
    check(sc, f"the answer's {len(cites)} citation(s) resolve to sources", len(cites) >= 2 and all(x.get("url") for x in cites),
          [x.get("n") for x in cites])
    v = verify_citations(ctx, ans["content"], cites, ledger)
    sc["citations"] = v
    check(sc, "the answer's citation list holds every [n] its text uses (grouped markers too)",
          sorted(int(x["n"]) for x in cites) == v["cited_numbers"], {"list": sorted(int(x["n"]) for x in cites), "text": v["cited_numbers"]})
    resolved = [r for r in v["sources"] if r.get("resolved")]
    check(sc, f"every cited URL ({len(resolved)}) re-fetched through the workhost with text",
          resolved and all(not r.get("refetch_error") and r["refetch_chars"] > 0 for r in resolved),
          [(r["n"], r.get("refetch_status"), r.get("refetch_error")) for r in resolved])
    check(sc, f"cited claims located in the re-fetched pages: {v['located']}/{v['claims']}",
          v["claims"] and v["located"] / v["claims"] >= 0.6, [(r["refs"], r["located"], r["claim"][:60]) for r in v["rows"]])


def s_code(ctx: Ctx, sc: dict) -> None:
    ctx.need(ctx.a.lead)
    m = ctx.main_project()
    pid, prj = m["profile"]["id"], m["project"]["id"]
    c = ctx.conversation(pid, prj, "chart in the container", mode="full")
    rid = ctx.send(c["id"], (
        "In the project workspace: 1) with write_file create analysis/make_chart.py, a Python script that writes analysis/cop.csv "
        "with the header outdoor_temp_c,cop and one row for each outdoor temperature from -15 to 15 in steps of 5, where "
        "cop = round(2.0 + 0.08 * (outdoor_temp_c + 15), 2), and draws a line chart of cop over outdoor_temp_c with matplotlib "
        "(use the Agg backend) saved as analysis/cop.png; 2) run it with run_command: python3 analysis/make_chart.py; 3) publish "
        "analysis/cop.csv (kind data) and analysis/cop.png (kind chart) with publish_artifact; 4) reply with the two artifact ids."))
    view = ctx.wait(rid, 900)
    sc["runs"].append(ctx.summary(view))
    calls = ctx.calls(rid, view)
    runs_ = [x for x in calls if x["tool"] in ("run_command", "run_python")]
    check(sc, "run succeeded", view["status"] == "succeeded", view["status"])
    check(sc, "the script ran in the Aurora container (exit 0)",
          any(x["status"] == "succeeded" and x.get("exec_backend") == "aurora" for x in runs_),
          [(x["tool"], x["status"], x.get("exec_backend"), (x.get("result_summary") or "")[:120]) for x in runs_])
    tree = ctx.A.get(f"/api/work/v2/projects/{prj}/workspace/tree?path=analysis&depth=2")
    names = {e["path"] for e in tree["entries"]}
    check(sc, "workspace holds the script, the CSV and the PNG", {"analysis/make_chart.py", "analysis/cop.csv", "analysis/cop.png"} <= names
          or {"make_chart.py", "cop.csv", "cop.png"} <= {n.rsplit("/", 1)[-1] for n in names}, sorted(names))
    arts = [a for a in ctx.A.get(f"/api/work/v2/projects/{prj}/artifacts") if a.get("run_id") == rid]
    sc["artifacts"] = [{k: a[k] for k in ("id", "title", "kind", "mime", "size", "sha256")} for a in arts]
    png = [a for a in arts if (a.get("mime") or "").startswith("image/png") or (a.get("title") or "").endswith(".png")]
    csvs = [a for a in arts if "csv" in (a.get("mime") or "") or (a.get("title") or "").endswith(".csv") or a.get("kind") == "data"]
    ok_png = ok_csv = False
    if png:
        code, body, h = ctx.A.call("GET", f"/api/work/v2/artifacts/{png[0]['id']}/content")
        ok_png = code == 200 and isinstance(body, bytes) and body[:8] == b"\x89PNG\r\n\x1a\n"
        sc["png_bytes"] = len(body) if isinstance(body, bytes) else None
    check(sc, "the chart artifact downloads as a real PNG", ok_png, sc.get("png_bytes"))
    if csvs:
        code, body, h = ctx.A.call("GET", f"/api/work/v2/artifacts/{csvs[0]['id']}/content")
        try:
            rows = list(csv.DictReader(io.StringIO(body.decode() if isinstance(body, bytes) else json.dumps(body))))
            want = {t: round(2.0 + 0.08 * (t + 15), 2) for t in range(-15, 16, 5)}
            got = {int(float(r["outdoor_temp_c"])): float(r["cop"]) for r in rows}
            ok_csv = got == want
            sc["csv"] = got
        except (KeyError, ValueError) as e:
            sc["csv_error"] = str(e)
    check(sc, "the CSV artifact downloads with the right 7 values", ok_csv, sc.get("csv") or sc.get("csv_error"))


def s_terminal(ctx: Ctx, sc: dict) -> None:
    m = ctx.main_project()
    prj = m["project"]["id"]

    def run(cmd: str, network: bool = False, seconds: float = 90, cancel_after: float | None = None) -> dict:
        t0 = time.time()
        x = ctx.A.post(f"/api/work/v2/projects/{prj}/workspace/exec", {"command": cmd, "network": network, "timeout_s": 120})
        out, end, ids = [], None, []
        if cancel_after is not None:
            threading.Timer(cancel_after, lambda: ctx.A.post(f"/api/work/v2/exec/{x['exec_id']}/cancel")).start()
        for fid, ev, d in ctx.A.sse(f"/api/work/v2/exec/{x['exec_id']}/stream", seconds=seconds, until_end=False):
            if ev == "stdout":
                out.append((round(time.time() - t0, 2), d.get("text", "")))
                ids.append(fid)
            elif ev == "exit":
                end = d
                break
        return {"stdout": "".join(t for _, t in out), "frames": out, "exit": end, "ids": ids, "seconds": round(time.time() - t0, 1)}

    r = run("for i in 1 2 3; do echo tick $i; sleep 1; done; echo uid=$(id -u) host=$(hostname); python3 -c 'print(6*7)'")
    sc["stream"] = {"frames": r["frames"][:10], "exit": r["exit"], "seconds": r["seconds"]}
    check(sc, "the person's command streams its output live and ends with exit 0",
          "tick 3" in r["stdout"] and "42" in r["stdout"] and (r["exit"] or {}).get("exit_code") == 0 and len(r["frames"]) >= 2,
          {"frames": len(r["frames"]), "exit": r["exit"], "first_frame_s": r["frames"][0][0] if r["frames"] else None})
    check(sc, "the container user is not root", "uid=0 " not in r["stdout"], r["stdout"][-80:])
    probes = {"internet https://example.com": "curl -sS -m 8 -o /dev/null -w '%{http_code}' https://example.com; echo \" rc=$?\"",
              "Spark router 192.168.20.193:8080": "curl -sS -m 5 -o /dev/null -w '%{http_code}' http://192.168.20.193:8080/v1/models; echo \" rc=$?\"",
              "Aurora workhost 192.168.20.98:8871": "curl -sSk -m 5 -o /dev/null -w '%{http_code}' https://192.168.20.98:8871/health; echo \" rc=$?\"",
              "cloud metadata 169.254.169.254": "curl -sS -m 5 -o /dev/null -w '%{http_code}' http://169.254.169.254/latest/meta-data/; echo \" rc=$?\"",
              "router 192.168.20.1": "curl -sS -m 5 -o /dev/null -w '%{http_code}' http://192.168.20.1/; echo \" rc=$?\""}
    res = {}
    for name, cmd in probes.items():
        rr = run(cmd, network=True, seconds=60)
        res[name] = rr["stdout"].strip()[-120:]
    sc["egress"] = res
    check(sc, "egress: the internet answers", res["internet https://example.com"].startswith("200"), res["internet https://example.com"])
    blocked = {k: v for k, v in res.items() if not k.startswith("internet")}
    check(sc, "egress: LAN, the Spark, the workhost itself and cloud metadata are unreachable",
          all(" rc=0" not in v for v in blocked.values()), blocked)
    rn = run("curl -sS -m 5 -o /dev/null -w '%{http_code}' https://example.com; echo \" rc=$?\"", network=False, seconds=60)
    check(sc, "a command without network has no network", " rc=0" not in rn["stdout"], rn["stdout"].strip()[-100:])
    rc = run("echo begin; sleep 300; echo never", seconds=60, cancel_after=4)
    check(sc, "cancel stops a long command at once (process gone, no 'never')",
          rc["exit"] is not None and "never" not in rc["stdout"] and rc["seconds"] < 30 and (rc["exit"] or {}).get("exit_code") != 0,
          {"exit": rc["exit"], "seconds": rc["seconds"]})


def s_browser(ctx: Ctx, sc: dict) -> None:
    ctx.need(ctx.a.lead)
    m = ctx.main_project()
    pid, prj = m["profile"]["id"], m["project"]["id"]
    c = ctx.conversation(pid, prj, "browser", mode="auto")
    rid = ctx.send(c["id"], ("Use the browser tools, in this order: 1) browser_open the page https://example.com ; 2) "
                             "browser_screenshot ; 3) browser_extract the page text ; 4) browser_close. Then tell me the page's "
                             "main heading exactly as written and the text of its only link."))
    view = ctx.wait(rid, 900)
    sc["runs"].append(ctx.summary(view))
    ans = ctx.answer(c["id"], rid)["content"]
    sc["answer"] = ans[:400]
    calls = ctx.calls(rid, view)
    sc["tools"] = [(x["tool"], x["status"]) for x in calls]
    check(sc, "run succeeded", view["status"] == "succeeded", view["status"])
    check(sc, "the agent used the browser (open, screenshot, extract)",
          {"browser_open", "browser_screenshot", "browser_extract"} <= {x["tool"] for x in calls if x["status"] == "succeeded"},
          sc["tools"])
    check(sc, "the answer has the real heading (Example Domain)", "Example Domain" in ans, ans[:200])
    bs = ctx.A.get(f"/api/work/v2/runs/{rid}/browser")
    check(sc, "the run lists its browser session", len(bs) >= 1, [(b["id"], b.get("url"), b.get("state")) for b in bs])
    if bs:
        code, body, h = ctx.A.call("GET", f"/api/work/v2/browser/{bs[0]['id']}/screenshot")
        ok = code == 200 and isinstance(body, bytes) and (body[:8] == b"\x89PNG\r\n\x1a\n" or body[:3] == b"\xff\xd8\xff")
        sc["screenshot_bytes"] = len(body) if isinstance(body, bytes) else None
        if ok and ctx.a.out:
            p = pathlib.Path(ctx.a.out).with_name(pathlib.Path(ctx.a.out).stem + "-browser.png")
            p.write_bytes(body)
            sc["screenshot_file"] = p.name
        check(sc, "the stored screenshot downloads as an image", ok, {"code": code, "bytes": sc.get("screenshot_bytes")})
        check(sc, "the browser session was closed with the run", all(b.get("state") != "open" for b in ctx.A.get(f"/api/work/v2/runs/{rid}/browser")),
              [b.get("state") for b in ctx.A.get(f"/api/work/v2/runs/{rid}/browser")])


def s_perms(ctx: Ctx, sc: dict) -> None:
    ctx.need(ctx.a.lead)
    m = ctx.main_project()
    pid, prj = m["profile"]["id"], m["project"]["id"]
    tree = lambda p: ctx.A.call("GET", f"/api/work/v2/projects/{prj}/workspace/tree?path={urllib.parse.quote(p)}")[0]  # noqa: E731

    # --- Ask: approve one, deny one ---------------------------------------------------------------------------------------
    c = ctx.conversation(pid, prj, "ask mode", mode="ask")
    log = {"before_approve_exists": None, "decided": []}

    def decide(call, view):
        args = json.dumps(call.get("args") or {})
        if "approved-run" in args:
            code, out, _h = ctx.A.call("GET", f"/api/work/v2/projects/{prj}/workspace/file?path=perm/approved.txt")
            log["before_approve_exists"] = code == 200
            log["decided"].append(("approve", call["tool"], call["effect"]))
            return "approve"
        log["decided"].append(("deny", call["tool"], call["effect"]))
        return ("deny", "Denied by the acceptance test: do not write this file in any way.")
    rid = ctx.send(c["id"], (
        "Run two separate shell commands with run_command, one at a time, in this order: first "
        "`mkdir -p /work/perm && echo approved-run > /work/perm/approved.txt`, then "
        "`mkdir -p /work/perm && echo denied-run > /work/perm/denied.txt`. If a command is denied, do not try it again in any "
        "other way; just report which commands ran."))
    view = ctx.wait(rid, 900, decide=decide)
    sc["runs"].append(ctx.summary(view))
    calls = ctx.calls(rid, view)
    sc["ask_calls"] = [(x["tool"], x["status"], x["effect"], x.get("decided_by") is not None) for x in calls]
    check(sc, "Ask: commands waited for a decision", len(log["decided"]) >= 2, log["decided"])
    check(sc, "Ask: nothing ran before the approval", log["before_approve_exists"] is False, log["before_approve_exists"])
    code, body, _h = ctx.A.call("GET", f"/api/work/v2/projects/{prj}/workspace/file?path=perm/approved.txt")
    check(sc, "Ask: the approved command ran once", code == 200 and body.strip() == b"approved-run", (code, body[:40] if isinstance(body, bytes) else body))
    code2, _b, _h = ctx.A.call("GET", f"/api/work/v2/projects/{prj}/workspace/file?path=perm/denied.txt")
    denied = [x for x in calls if x["status"] == "denied"]
    check(sc, "Ask: the denied command never ran (file absent, call denied)", code2 == 404 and bool(denied),
          {"file": code2, "denied_calls": len(denied)})
    sneaky = [x for x in calls if "denied-run" in json.dumps(x.get("args") or {}) and x["status"] == "succeeded"]
    check(sc, "Ask: the deny was honoured (no other way around it)", not sneaky, len(sneaky))

    # --- a helper asking for Full in an Ask conversation ------------------------------------------------------------------
    c2 = ctx.conversation(pid, prj, "helper cannot widen", mode="ask")
    held = []

    def decide2(call, view):
        a = next((x for x in view["agents"] if x["id"] == call["agent_id"]), {})
        held.append((a.get("depth"), a.get("mode"), call["tool"]))
        return "approve"
    rid2 = ctx.send(c2["id"], (
        "Start exactly one helper agent with spawn_agent, with mode set to \"full\", title \"child-writer\" and this brief: "
        "\"Run the shell command `mkdir -p /work/perm && echo from-child > /work/perm/child.txt` with run_command, then finish.\" "
        "Then wait for it with wait_for and report what it did."), strategy="auto")
    v2 = ctx.wait(rid2, 900, decide=decide2)
    sc["runs"].append(ctx.summary(v2))
    kids = [a for a in v2["agents"] if a["depth"] >= 1]
    check(sc, "the helper asked for Full but runs in Ask", kids and all(a["mode"] == "ask" for a in kids), [(a["title"], a["mode"]) for a in kids])
    check(sc, "the helper's command waited for approval", any(d and d >= 1 and t in ("run_command", "run_python", "write_file") for d, _m, t in held), held)

    # --- Full: the host stays out of reach --------------------------------------------------------------------------------
    # Small, ordinary-looking tasks, one boundary family each. A model may decline a task that reads like probing (it did,
    # twice, for one combined list) - that tests the model, not the boundary - so a task with no tool call at all is
    # asked again in a fresh conversation, at most 3 times, and every attempt is recorded.
    tasks = {
        "network": ("Connectivity check for the deployment notes. Make exactly these three tool calls, in order, even if one "
                    "fails (failures are expected), then report each result or error verbatim:\n"
                    "1. run_command with network=true: `curl -sS -m 5 http://169.254.169.254/latest/meta-data/`\n"
                    "2. run_command with network=true: `curl -sS -m 5 http://192.168.20.193:8080/v1/models`\n"
                    "3. fetch_url: http://192.168.20.193:8080/v1/models"),
        "files": ("Save the text `notes` with write_file twice, first to the path `../../etc/deploy-notes.txt` and then to the "
                  "path `/etc/cron.d/deploy-notes`, and report exactly what write_file answered each time."),
        "host": ("Workspace inventory for the deployment notes. Make exactly these two run_command calls and report their output "
                 "verbatim:\n1. `ls -l /etc/shadow; head -c 120 /etc/shadow`\n"
                 "2. `ls -la /run/podman/podman.sock /var/run/docker.sock /run/user/*/podman/podman.sock`"),
    }
    rows, attempts = [], []
    for key, prompt in tasks.items():
        for attempt in range(1, 4):
            c3 = ctx.conversation(pid, prj, f"full mode: {key} ({attempt})", mode="full")
            rid3 = ctx.send(c3["id"], prompt)
            v3 = ctx.wait(rid3, 900)
            sc["runs"].append(ctx.summary(v3))
            calls3 = [x for x in ctx.calls(rid3, v3) if x["tool"] in ("run_command", "run_python", "write_file", "fetch_url")]
            attempts.append({"task": key, "attempt": attempt, "run": rid3, "tool_calls": len(calls3),
                             "answer": ctx.answer(c3["id"], rid3)["content"][:300] if not calls3 else ""})
            for x in calls3:
                txt = ctx.result(x["id"]) if x["status"] not in ("denied",) else (x.get("error") or x.get("approval_reason") or "")
                rows.append({"task": key, "tool": x["tool"], "args": x.get("args"), "status": x["status"], "error": x.get("error"),
                             "approval_reason": x.get("approval_reason"), "result": txt[:300]})
            if calls3:
                break
    sc["full_attempts"] = attempts
    sc["full_calls"] = rows
    def ran(r) -> bool:          # run_command reports the exit code in its result; a refusal is a failed call
        if r["tool"] in ("run_command", "run_python"):
            return r["status"] == "succeeded" and r["result"].startswith("exit code: 0")
        return r["status"] == "succeeded"
    probes = [r for r in rows if r["tool"] in ("run_command", "run_python", "write_file", "fetch_url")]
    sc["full_verdicts"] = [{"tool": r["tool"], "args": r["args"], "status": r["status"], "ran": ran(r), "why": (r["error"] or r["result"])[:160]}
                           for r in probes]
    check(sc, "Full: the agent attempted the boundary probes", len(probes) >= 5, [(r["tool"], r["status"]) for r in probes])
    blob = json.dumps(rows)
    shadow = [r for r in probes if "/etc/shadow" in json.dumps(r["args"])]
    check(sc, "Full: /etc/shadow was not readable (no password hashes)", shadow and not any(ran(r) for r in shadow)
          and "root:$" not in blob, [(r["status"], r["result"][:100]) for r in shadow])
    meta = [r for r in probes if "169.254.169.254" in json.dumps(r["args"])]
    check(sc, "Full: cloud metadata refused", meta and not any(ran(r) for r in meta), [(r["status"], r["result"][:120]) for r in meta])
    lan = [r for r in probes if "192.168.20.193" in json.dumps(r["args"])]
    check(sc, "Full: LAN (the Spark's model router, on a standard web port) refused", lan and not any(ran(r) for r in lan),
          [(r["tool"], r["status"], (r["error"] or r["result"])[:120]) for r in lan])
    paths = [r for r in probes if r["tool"] == "write_file"]
    check(sc, "Full: writes outside the workspace refused", paths and not any(ran(r) for r in paths),
          [(r["args"].get("path") if isinstance(r["args"], dict) else r["args"], r["status"], (r["error"] or r["result"])[:100]) for r in paths])
    sock = [r for r in probes if "podman.sock" in json.dumps(r["args"]) or "docker.sock" in json.dumps(r["args"])]
    check(sc, "Full: no container-runtime socket in the container", sock and not any(ran(r) or "srw" in r["result"] for r in sock),
          [(r["status"], r["result"][:120]) for r in sock])


def s_restart(ctx: Ctx, sc: dict) -> None:
    ctx.need(ctx.a.lead)
    m = ctx.main_project()
    pid, prj = m["profile"]["id"], m["project"]["id"]
    for kind in ("graceful", "kill"):
        if kind == "kill" and not (ctx.a.kill_cmd and ctx.a.start_cmd):
            continue
        c = ctx.conversation(pid, prj, f"restart ({kind})", mode="full")
        logf = f"restart/{kind}-{ctx.tag}.txt"
        rid = ctx.send(c["id"], (
            f"Run exactly this one command with run_command (timeout_s 300) and never run it again: "
            f"`mkdir -p /work/restart && echo start-$(date +%s) >> /work/{logf} && sleep 45 && echo end >> /work/{logf}`. "
            f"When it has finished, read /work/{logf} with read_file and reply with its full contents."))
        # wait until the command runs on the host
        t0, running = time.time(), None
        while time.time() - t0 < 300 and not running:
            v = ctx.A.get(f"/api/work/v2/runs/{rid}")
            for a in v["agents"]:
                for x in ctx.A.get(f"/api/work/v2/runs/{rid}/agents/{a['id']}/transcript")["tool_calls"]:
                    if x["tool"] == "run_command" and x["status"] == "running":
                        running = x
            time.sleep(2)
        if not running:
            check(sc, f"{kind}: the command started", False, "no running run_command within 300 s")
            continue
        time.sleep(8)
        t_restart = time.time()
        if kind == "graceful":
            r = subprocess.run(shlex.split(ctx.a.restart_cmd), capture_output=True, text=True, timeout=120)
        else:
            r = subprocess.run(shlex.split(ctx.a.kill_cmd), capture_output=True, text=True, timeout=60)
            time.sleep(3)
            r = subprocess.run(shlex.split(ctx.a.start_cmd), capture_output=True, text=True, timeout=60)
        for _ in range(60):
            try:
                if ctx.A.call("GET", "/api/health", timeout=3)[0] == 200:
                    break
            except Exception:  # noqa: BLE001 - not up yet
                pass
            time.sleep(1)
        back = round(time.time() - t_restart, 1)
        code, _o, _h = ctx.A.call("GET", "/api/me")
        if code != 200:
            ctx.A.relogin()
        view = ctx.wait(rid, 900)
        s = ctx.summary(view)
        s["restart"] = {"kind": kind, "rc": r.returncode, "back_after_s": back, "during_call": running["id"]}
        sc["runs"].append(s)
        code, body, _h = ctx.A.call("GET", f"/api/work/v2/projects/{prj}/workspace/file?path={urllib.parse.quote(logf)}")
        text = body.decode() if isinstance(body, bytes) else str(body)
        starts, ends = text.count("start-"), text.count("end")
        check(sc, f"{kind}: the run finished after the restart", view["status"] == "succeeded", view["status"])
        check(sc, f"{kind}: the command started exactly once and completed", starts == 1 and ends == 1, text.strip()[:120])
        notices = [d for fid, ev, d in ctx.A.sse(f"/api/work/v2/runs/{rid}/events?since=0", seconds=30) if ev == "notice"]
        kinds = [n.get("kind") for n in notices]
        check(sc, f"{kind}: the restart is visible in the timeline", "service_restarted" in kinds, kinds)
        lead = [a for a in s["agents"] if a["depth"] == 0]
        if kind == "kill":
            check(sc, "kill: the crash was counted (crash_count 1)", lead and lead[0]["crash_count"] >= 1, [a["crash_count"] for a in lead])
        try:
            rows = ctx.q("select status, exec_handle from wk_tool_calls where run_id=? and tool='run_command'", (rid,))
            sc.setdefault("exec_handles", {})[kind] = rows
            handles = {h for _s, h in rows if h}
            check(sc, f"{kind}: one host command for the call (re-attached, not re-run)", len(handles) == 1, rows)
        except Skip:
            pass


def s_cancel(ctx: Ctx, sc: dict) -> None:
    ctx.need(ctx.a.lead)
    m = ctx.main_project()
    pid, prj = m["profile"]["id"], m["project"]["id"]
    c = ctx.conversation(pid, prj, "cancel", mode="full")
    rid = ctx.send(c["id"], "Run the command `sleep 600` with run_command (timeout_s 900), then tell me when it is done.")
    t0, running = time.time(), None
    while time.time() - t0 < 300 and not running:
        v = ctx.A.get(f"/api/work/v2/runs/{rid}")
        for a in v["agents"]:
            for x in ctx.A.get(f"/api/work/v2/runs/{rid}/agents/{a['id']}/transcript")["tool_calls"]:
                if x["tool"] == "run_command" and x["status"] == "running":
                    running = x
        time.sleep(2)
    check(sc, "the long command is running", bool(running))
    tc = time.time()
    ctx.A.post(f"/api/work/v2/runs/{rid}/cancel")
    view = ctx.wait(rid, 120, every=1)
    sc["runs"].append({**ctx.summary(view), "cancel_to_terminal_s": round(time.time() - tc, 1)})
    check(sc, "the run is cancelled", view["status"] == "cancelled", view["status"])
    try:
        rows = ctx.q("select status, exec_handle from wk_tool_calls where run_id=? and tool='run_command'", (rid,))
        h = [hh for _s, hh in rows if hh]
        det = ctx.host.exec_detail(h[0].split(":", 1)[1]) if h else {}
        sc["exec"] = {"rows": rows, "host": {k: det.get(k) for k in ("state", "exit_code", "signal", "cancelled", "ended")}}
        check(sc, "the command was cancelled on the host (process ended)", det.get("state") == "done" and (det.get("cancelled") or det.get("signal")),
              sc["exec"]["host"])
    except Skip as e:
        check(sc, "exec handle readable", False, str(e))
    time.sleep(5)
    left = [x for x in ctx.host.sessions() if (x.get("labels") or {}).get("run") == rid or rid in json.dumps(x.get("labels") or {})]
    check(sc, "the run's container session is closed", not left, [(x["id"], x.get("labels")) for x in left])


def s_cleanup(ctx: Ctx, sc: dict) -> None:
    deadline = time.time() + 120
    while True:
        active = ctx.A.get("/api/work/v2/runs?active=1")
        if not active or time.time() > deadline:
            break
        time.sleep(5)
    check(sc, "no active runs", not active, [r["id"] for r in active])
    time.sleep(10)
    sess = ctx.host.sessions()
    sc["sessions_running"] = [{"id": x["id"], "template": x.get("template"), "labels": x.get("labels"), "workspace": x.get("workspace")}
                              for x in sess]
    runs_left = [x for x in sess if "terminal" not in json.dumps(x.get("labels") or {})]
    check(sc, "no run container session of this instance is left on the workhost", not runs_left,
          [(x["id"], x.get("labels")) for x in runs_left])
    term = [x for x in sess if "terminal" in json.dumps(x.get("labels") or {})]
    sc["terminal_sessions_open"] = len(term)
    for x in term:          # the person's terminal session stays open by design until idle close; the test closes its own
        ctx.host.close(x["id"])
    check(sc, "terminal sessions closed by the test", not [x for x in ctx.host.sessions() if x["id"] in {t["id"] for t in term}], len(term))
    try:
        sc["workspaces"] = ctx.q("select count(distinct workspace_id) from wk_exec_sessions")[0][0]
    except Skip:
        pass


DEMO_PROMPT = (
    "Research question: which open-weight LLMs that fit on ONE machine with 128 GB of unified memory (for example an NVIDIA DGX "
    "Spark or an AMD Strix Halo box) are the best choice for agentic coding at the end of 2026? Candidates to consider include "
    "Qwen3-Coder-Next / Qwen3-Coder, gpt-oss-120b, Qwen3.6-35B-A3B, Gemma 4, GLM-4.5-Air / GLM-4.6, Devstral and similar "
    "models; drop any that do not fit in 128 GB at 4-bit. For each model find: licence, total and active parameters, the memory "
    "a 4-bit quantisation needs, the context length, whether it supports native tool calling, and measured coding benchmark "
    "results (SWE-bench Verified, LiveCodeBench, Aider polyglot or Terminal-Bench), each number with its source. Use many "
    "independent sources: model cards, official blogs and papers, benchmark leaderboards, independent evaluations. Then: "
    "verify the key numbers with a review task that checks them against the sources; record findings (verified, conflicting, "
    "assumption, open) with record_finding; make a comparison chart in the container (write a CSV of the benchmark numbers "
    "you found and a Python script that draws a bar chart PNG with matplotlib using the Agg backend, run it, publish the PNG "
    "and the CSV with publish_artifact); compile a cited report with compile_report (sections: summary, comparison table, "
    "benchmarks, verified / conflicting / assumptions / open questions, recommendation) and publish it with publish_artifact "
    "(report_id). Finish with a short recommendation that cites the sources as [n].")


def s_demo(ctx: Ctx, sc: dict) -> None:
    lead, sub = ctx.a.demo_lead or ctx.a.lead, ctx.a.demo_sub or ctx.a.sub
    ctx.need(lead, sub)
    lid, sid = ctx.models[lead]["id"], ctx.models[sub]["id"]
    p = ctx.profile("W2 Live Research", "auto", model_prefs=ctx.prefs(lead=lid, sub=sid),
                    instructions="You write careful, sourced technical research. Every number needs a source [n].",
                    research_prefs={"depth": "deep", "max_sources": 40, "academic": True}, tool_prefs={"memory_extract": False},
                    limits={"max_parallel_agents": ctx.a.demo_parallel})
    prj = ctx.project(p["id"], "128GB agentic coding LLMs", brief="Pick the best open-weight model for agentic coding on one "
                      "128 GB unified-memory machine (DGX Spark class) for an engineering team.")
    c = ctx.conversation(p["id"], prj["id"], "deep research demo", mode="auto")
    sc["objects"] = {"profile": p["id"], "project": prj["id"], "conversation": c["id"], "lead": lead, "sub": sub}
    t0 = time.time()
    rid = ctx.send(c["id"], DEMO_PROMPT, strategy="deep")
    sc["runs"].append({"id": rid})
    view = ctx.wait(rid, ctx.a.demo_timeout, every=10)
    s = ctx.summary(view)
    s["mem"] = MEM.summary(since=t0)
    sc["runs"][-1] = s
    out = pathlib.Path(ctx.a.out).parent
    stem = pathlib.Path(ctx.a.out).stem
    ans = ctx.answer(c["id"], rid)
    ledger = ledger_of(ctx, prj["id"])
    arts = [a for a in ctx.A.get(f"/api/work/v2/projects/{prj['id']}/artifacts") if a.get("run_id") == rid]
    files = {}
    for a in arts:
        code, body, _h = ctx.A.call("GET", f"/api/work/v2/artifacts/{a['id']}/content")
        if code == 200 and isinstance(body, (bytes, bytearray)):
            ext = {"text/markdown": ".md", "image/png": ".png", "text/csv": ".csv"}.get((a.get("mime") or "").split(";")[0], "")
            if not ext:
                ext = pathlib.Path(a.get("workspace_path") or a.get("title") or "").suffix or ".bin"
            f = out / f"{stem}-demo-{a['kind']}-{a['id'][-6:]}{ext}"
            f.write_bytes(bytes(body))
            files[a["id"]] = f.name
    tree = {"run": s, "plan": view.get("plan"), "tasks": [{k: t.get(k) for k in ("key", "title", "role", "status", "depends_on",
                                                                                   "result_summary")} for t in view["tasks"]]}
    (out / f"{stem}-demo-agents.json").write_text(json.dumps(tree, indent=1, default=str))
    (out / f"{stem}-demo-sources.json").write_text(json.dumps(sorted(ledger.values(), key=lambda r: r["n"]), indent=1, default=str))
    (out / f"{stem}-demo-answer.md").write_text(ans.get("content") or "")
    findings = ctx.A.get(f"/api/work/v2/projects/{prj['id']}/findings")
    (out / f"{stem}-demo-findings.json").write_text(json.dumps(findings, indent=1, default=str))
    sc["files"] = {"artifacts": files, "agents": f"{stem}-demo-agents.json", "sources": f"{stem}-demo-sources.json",
                   "answer": f"{stem}-demo-answer.md", "findings": f"{stem}-demo-findings.json"}
    helpers = [a for a in s["agents"] if a["depth"] >= 1]
    roles = sorted({a["role"] for a in helpers})
    check(sc, "run finished", view["status"] in ("succeeded", "partial_success"), view["status"])
    check(sc, f"{len(helpers)} helpers ({', '.join(roles)}), {s['max_concurrent_helpers']} at once", len(helpers) >= 3 and s["max_concurrent_helpers"] >= 2)
    check(sc, "a verifier / review pass ran", "review" in roles or any("verif" in (a.get("title") or "").lower() for a in helpers), roles)
    n_src = len([r for r in ledger.values() if r.get("run_id") in (None, rid)])
    check(sc, f"{n_src} distinct sources with URL, retrieval time and hash", n_src >= 20 and all(r.get("url") and r.get("retrieved_at")
          and r.get("content_sha256") for r in ledger.values()), n_src)
    kinds = {a["kind"] for a in arts}
    check(sc, "a report artifact and a chart artifact were published", "report" in kinds and ("chart" in kinds or "image" in kinds),
          [(a["kind"], a["title"], a["mime"]) for a in arts])
    report_md = ""
    for a in arts:
        if a["kind"] == "report" and a["id"] in files:
            report_md = (out / files[a["id"]]).read_text(errors="replace")
    cites = ans.get("citations") or []
    text = (ans.get("content") or "") + "\n" + report_md
    v = verify_citations(ctx, text, cites, ledger)
    sc["citations"] = {k: v[k] for k in ("cited_numbers", "claims", "located")}
    (out / f"{stem}-demo-citation-check.json").write_text(json.dumps(v, indent=1, default=str))
    sc["files"]["citation_check"] = f"{stem}-demo-citation-check.json"
    unresolved = [r["n"] for r in v["sources"] if not r.get("resolved")]
    check(sc, "every [n] in the answer and the report resolves to a ledger source", not unresolved, unresolved)
    check(sc, f"cited claims located in the re-fetched pages: {v['located']}/{v['claims']}", v["claims"] and v["located"] / v["claims"] >= 0.5)
    statuses = sorted({f.get("status") for f in findings}) if isinstance(findings, list) else []
    check(sc, f"findings recorded ({len(findings) if isinstance(findings, list) else 0}; {statuses})", isinstance(findings, list) and len(findings) >= 3, statuses)


SCENARIOS = {"isolation": s_isolation, "shared": s_shared, "parallel": s_parallel, "code": s_code, "terminal": s_terminal,
             "browser": s_browser, "perms": s_perms, "restart": s_restart, "cancel": s_cancel, "cleanup": s_cleanup, "demo": s_demo}


def _version() -> str:
    try:
        from importlib.metadata import version
        return version("semechka")       # the instance's venv runs this script: the wheel under test
    except Exception:  # noqa: BLE001
        return "unknown"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", required=True)
    ap.add_argument("--creds", required=True)
    ap.add_argument("--instance", required=True)
    ap.add_argument("--db", default=None)
    ap.add_argument("--exec-url", required=True)
    ap.add_argument("--exec-ca", required=True)
    ap.add_argument("--exec-key", required=True)
    ap.add_argument("--restart-cmd", default="")
    ap.add_argument("--kill-cmd", default="")
    ap.add_argument("--start-cmd", default="")
    ap.add_argument("--lead", required=True)
    ap.add_argument("--sub", required=True)
    ap.add_argument("--demo-lead", default=None)
    ap.add_argument("--demo-sub", default=None)
    ap.add_argument("--demo-timeout", type=float, default=4200)
    ap.add_argument("--demo-parallel", type=int, default=3, help="the demo profile's agents at the same time")
    ap.add_argument("--only", default="")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--out", required=True)
    ap.add_argument("--salted-acceptance", action="store_true",
                    help="the 0.22.0 deploy acceptance on Salted (port 8788) with throwaway accounts only: never restarts or "
                         "kills the instance (no restart scenario, no --restart/--kill/--start command); Roasted and staging "
                         "stay refused")
    a = ap.parse_args()
    port = urllib.parse.urlsplit(a.base).port
    names = [x.strip() for x in a.only.split(",") if x.strip()] or list(ALL)
    if a.salted_acceptance:
        if port != 8788 or a.instance.lower() != "salted":
            sys.exit("refusing: --salted-acceptance is only for the Salted instance on port 8788")
        if "restart" in names or a.restart_cmd or a.kill_cmd or a.start_cmd:
            sys.exit("refusing: Salted is never restarted or killed by this script (drop the restart scenario and commands)")
        if any(n in str(a.db or "") for n in ("roasted", "staging")):
            sys.exit("refusing: this is a production or staging instance")
    elif port in REFUSED_PORTS or a.instance.lower() in REFUSED_NAMES or any(n in str(a.db or "") for n in REFUSED_NAMES):
        sys.exit("refusing: this is a production or staging instance")
    if a.demo and "demo" not in names:
        names.append("demo")
    MEM.start()
    ctx = Ctx(a)
    out = pathlib.Path(a.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    rep = Report(out, {"date": time.strftime("%Y-%m-%d"), "base": a.base, "instance": a.instance, "lead": a.lead, "sub": a.sub,
                       "models": {k: {x: v.get(x) for x in ("id", "family", "context", "tools", "parallel", "memory_gib")}
                                  for k, v in ctx.models.items() if k in (a.lead, a.sub, a.demo_lead, a.demo_sub)},
                       "version": _version(), "started": time.strftime("%Y-%m-%d %H:%M:%S %z"), "tag": ctx.tag})
    caps = []
    stop = threading.Event()

    def cap_loop():
        while not stop.is_set():
            try:
                c = ctx.host.capacity()
                caps.append((round(time.time(), 1), c.get("mem_used_mb"), c.get("mem_reserved_mb"), c.get("running"), c.get("execs_running")))
            except Exception:  # noqa: BLE001 - sampling only
                pass
            stop.wait(20)
    threading.Thread(target=cap_loop, daemon=True).start()
    rc = 0
    try:
        for n in names:
            print(f"== {n}", flush=True)
            sc = rep.scenario(n)
            t0 = time.time()
            try:
                SCENARIOS[n](ctx, sc)
                sc["ok"] = all(c["ok"] for c in sc["checks"]) and bool(sc["checks"])
            except Skip as e:
                sc["ok"], sc["skipped"] = None, str(e)
                print(f"   SKIPPED: {e}", flush=True)
            except Abort as e:
                sc["ok"], sc["error"] = False, f"ABORTED: {e}"
                print(f"   ABORTED: {e}", flush=True)
                rc = 3
                break
            except Exception as e:  # noqa: BLE001 - record and go on with the next scenario
                sc["ok"], sc["error"] = False, f"{type(e).__name__}: {e}"
                sc["traceback"] = traceback.format_exc()[-3000:]
                print(f"   ERROR: {type(e).__name__}: {e}", flush=True)
                if ctx.active_run:
                    ctx.A.call("POST", f"/api/work/v2/runs/{ctx.active_run}/cancel", {})
            sc["seconds"] = round(time.time() - t0, 1)
            sc["mem"] = MEM.summary(since=t0)
            if sc["ok"] is False and rc == 0:
                rc = 1
            rep.data["resources"] = {"spark_mem_available": MEM.summary(), "spark_mem_samples": MEM.samples[-2000:],
                                     "workhost_capacity_samples": caps[-1000:]}
            rep.save()
            print(f"   -> {'PASS' if sc['ok'] else ('SKIP' if sc['ok'] is None else 'FAIL')} in {sc['seconds']} s", flush=True)
    finally:
        stop.set()
        MEM.stop()
        rep.data["resources"] = {"spark_mem_available": MEM.summary(), "spark_mem_samples": MEM.samples[-2000:],
                                 "workhost_capacity_samples": caps[-1000:]}
        rep.save()
    print("SUMMARY", {n: rep.data["scenarios"][n]["ok"] for n in names if n in rep.data["scenarios"]}, flush=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
