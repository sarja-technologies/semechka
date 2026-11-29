"""Workspaces, session containers, capacity, the reaper and start-up reconcile."""
from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
from pathlib import Path

from . import netcheck
from . import podman as P
from .config import Config
from .execs import ExecManager
from .fsclient import FsHelper, RemoteWorkspace
from .paths import PathError, check_id, check_instance, disk_free_gb, ws_dir
from .store import Store

LABEL_KEY = re.compile(r"^[a-z0-9_.-]{1,40}$")
LABEL_VAL = re.compile(r"^[A-Za-z0-9_.:@-]{0,80}$")
SESSION_ID = re.compile(r"^s-[0-9a-f]{24}$")


def _clamp(v, lo, hi, default):
    if v is None:
        return default
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        raise PathError(400, "bad_request", "Limits must be numbers.")
    return max(lo, min(hi, v))


class Sessions:
    def __init__(self, cfg: Config, store: Store, execs: ExecManager, log):
        self.cfg, self.store, self.execs, self.log = cfg, store, execs, log
        self._lock = asyncio.Lock()
        self._usage: dict[str, tuple[float, int]] = {}      # ws -> (measured_at, bytes)
        self.egress_ok = False
        self.egress_detail = "not checked yet"
        self.images: set[str] = set()
        self.research = None                                # set by app (research.Research)
        self.fs = FsHelper(cfg, log)                        # every workspace file operation goes through it

    # ---- workspaces ----
    def ws_path(self, ws: str) -> tuple[dict, Path]:
        check_id(ws)
        row = self.store.workspace(ws)
        if not row:
            raise PathError(404, "not_found", "No such workspace.")
        return row, ws_dir(self.cfg.ws_root, row["instance"], ws)

    def workspace(self, ws: str) -> RemoteWorkspace:
        return RemoteWorkspace(self.fs, self.ws_path(ws)[1])

    async def put_workspace(self, ws: str, instance: str, quota_mb) -> dict:
        check_id(ws)
        check_instance(instance)
        quota = int(_clamp(quota_mb, self.cfg.quota_min_mb, self.cfg.quota_max_mb, self.cfg.quota_default_mb))
        row = self.store.workspace(ws)
        if row and row["instance"] != instance:
            raise PathError(409, "conflict", "This workspace id belongs to another instance.")
        if not row:
            self.check_disk()
        await self.fs.call("mkws", "", {"instance": instance, "ws": ws})
        ws_dir(self.cfg.ws_root, instance, ws)              # where it must be, no symlink on the way
        created = self.store.put_workspace(ws, instance, quota)
        if created:
            self.log("workspace_created", workspace=ws, instance=instance, quota_mb=quota)
        used = await self.usage(ws, max_age=0)
        return {"id": ws, "instance": instance, "quota_mb": quota, "used_mb": round(used / 1048576, 1), "created": created}

    async def get_workspace(self, ws: str) -> dict:
        row, _ = self.ws_path(ws)
        open_ = len(self.store.sessions(state="running", workspace=ws))
        used = await self.usage(ws)
        return {"id": ws, "instance": row["instance"], "quota_mb": row["quota_mb"], "used_mb": round(used / 1048576, 1),
                "sessions_open": open_}

    async def delete_workspace(self, ws: str, force: bool) -> dict:
        row, path = self.ws_path(ws)
        open_ = self.store.sessions(state="running", workspace=ws)
        if open_ and not force:
            raise PathError(409, "conflict", "The workspace has open sessions (use force=1 to close them).")
        for s in open_:
            await self.close(s["id"], "workspace_deleted")
        await RemoteWorkspace(self.fs, path).remove_all()
        self.store.delete_workspace(ws)
        self._usage.pop(ws, None)
        self.log("workspace_deleted", workspace=ws)
        return {"id": ws, "deleted": True}

    async def usage(self, ws: str, max_age: float = 30) -> int:
        at, n = self._usage.get(ws, (0.0, 0))
        if time.time() - at > max_age:
            _, path = self.ws_path(ws)
            n = await RemoteWorkspace(self.fs, path).usage_bytes()
            self._usage[ws] = (time.time(), n)
        return n

    async def check_quota(self, ws: str, extra: int = 0) -> None:
        row, _ = self.ws_path(ws)
        if await self.usage(ws) + extra > row["quota_mb"] * 1048576:
            raise PathError(507, "quota_exceeded", f"The workspace is over its quota of {row['quota_mb']} MB.")

    def note_write(self, ws: str, delta: int) -> None:
        at, n = self._usage.get(ws, (0.0, 0))
        if at:
            self._usage[ws] = (at, max(0, n + delta))

    def check_disk(self) -> None:
        free = disk_free_gb(Path(self.cfg.root))
        if free < self.cfg.disk_min_free_gb:
            raise PathError(507, "disk_low", "The execution host is short of disk space; nothing new is started.")

    # ---- sessions ----
    def reserved_mb(self) -> int:
        r = sum(s["mem_mb"] for s in self.store.sessions(state="running"))
        if self.research is not None:
            r += self.research.reserved_mb()
        return r

    async def create(self, body: dict) -> dict:
        ws = body.get("workspace")
        row, path = self.ws_path(ws if isinstance(ws, str) else "")
        tname = body.get("template", "work")
        tpl = self.cfg.templates.get(tname) if isinstance(tname, str) else None
        if tpl is None:
            raise PathError(400, "bad_request", "Unknown template.")
        network = body.get("network", "none")
        if network not in ("none", "egress"):
            raise PathError(400, "bad_request", "network must be none or egress.")
        network = tpl.network_forced or network
        if network == "egress" and not self.egress_ok:
            raise PathError(503, "egress_unavailable", "Internet access is unavailable: the host egress policy is not active.")
        if tpl.image not in self.images:
            raise PathError(503, "template_unavailable", f"The {tname} template is not installed on the execution host.")
        mem = int(_clamp(body.get("mem_mb"), tpl.mem_min, tpl.mem_max, tpl.mem_default))
        cpus = round(float(_clamp(body.get("cpus"), 0.25, tpl.cpus_max, tpl.cpus_default)), 2)
        ttl = int(_clamp(body.get("ttl_s"), self.cfg.ttl_min, self.cfg.ttl_max, self.cfg.ttl_default))
        labels = body.get("labels") or {}
        if not isinstance(labels, dict) or len(labels) > 8 or not all(
                isinstance(k, str) and LABEL_KEY.match(k) and isinstance(v, str) and LABEL_VAL.match(v) for k, v in labels.items()):
            raise PathError(400, "bad_request", "Up to 8 labels: keys a-z0-9_.- (1-40), values A-Za-z0-9_.:@- (0-80).")
        self.check_disk()
        await self.check_quota(ws)
        async with self._lock:
            running = self.store.sessions(state="running")
            if len(running) >= self.cfg.max_running:
                raise PathError(503, "capacity", "The execution host runs the maximum number of sessions; try again later.")
            if self.reserved_mb() + mem > self.cfg.mem_budget_mb:
                raise PathError(503, "capacity", "The execution host has no memory left for another session; try again later.")
            sid = "s-" + secrets.token_hex(12)
            now = time.time()
            deadline = now + ttl
            argv = P.session_argv(self.cfg, sid=sid, template_name=tname, tpl=tpl, ws_path=path, instance=row["instance"],
                                  workspace=ws, network=network, mem_mb=mem, cpus=cpus, deadline=deadline, labels=labels)
            r = await P.run(self.cfg, argv, timeout=90)
            if r.rc != 0:
                self.log("session_start_failed", session=sid, template=tname, rc=r.rc, err=r.err[-300:])
                await P.run(self.cfg, [self.cfg.podman, "rm", "-f", "-t", "0", P.session_container_name(sid)], timeout=30)
                raise PathError(502, "runtime_error", "The container could not be started.")
            sess = {"id": sid, "workspace": ws, "instance": row["instance"], "template": tname, "network": network,
                    "mem_mb": mem, "cpus": cpus, "pids": tpl.pids, "ttl_s": ttl, "deadline": deadline, "labels": labels,
                    "container": P.session_container_name(sid), "cgroup": "", "state": "running", "created_at": now,
                    "last_used_at": now}
            self.store.add_session(sess)
        ins = await P.run(self.cfg, [self.cfg.podman, "inspect", "--format", "{{.State.CgroupPath}}", sess["container"]], timeout=20)
        cg = ins.out.strip()
        if ins.rc == 0 and cg.startswith("/") and ".." not in cg:
            self.store.set_session_cgroup(sid, cg)
        self.log("session_created", session=sid, workspace=ws, template=tname, network=network, mem_mb=mem, cpus=cpus, ttl_s=ttl)
        return self.view(self.store.session(sid))

    def view(self, s: dict) -> dict:
        return {"id": s["id"], "state": s["state"], "workspace": s["workspace"], "instance": s["instance"],
                "template": s["template"], "network": s["network"], "mem_mb": s["mem_mb"], "cpus": s["cpus"],
                "pids": s["pids"], "ttl_s": s["ttl_s"], "deadline": s["deadline"], "created_at": s["created_at"],
                "last_used_at": s["last_used_at"], "labels": s["labels"], "ended_at": s.get("ended_at"),
                "end_reason": s.get("end_reason"),
                "execs_running": len(self.execs.running(s["id"])) if s["state"] == "running" else 0}

    def get(self, sid: str) -> dict:
        if not isinstance(sid, str) or not SESSION_ID.match(sid):
            raise PathError(404, "not_found", "No such session.")
        s = self.store.session(sid)
        if not s:
            raise PathError(404, "not_found", "No such session.")
        return s

    def running_session(self, sid: str) -> dict:
        s = self.get(sid)
        if s["state"] != "running":
            raise PathError(409, "conflict", f"The session is {s['state']}.")
        return s

    def list(self, labels: list[str], workspace: str | None, state: str | None) -> list[dict]:
        want: dict[str, str] = {}
        for lv in labels:
            k, eq, v = lv.partition("=")
            if not eq or not LABEL_KEY.match(k):
                raise PathError(400, "bad_request", "label filters look like key=value.")
            want[k] = v
        out = []
        for s in self.store.sessions(state=state, workspace=workspace):
            if all(s["labels"].get(k) == v for k, v in want.items()):
                out.append(self.view(s))
        return out

    async def close(self, sid: str, reason: str = "closed", state: str = "closed") -> dict:
        s = self.get(sid)
        if s["state"] == "running":
            for x in self.execs.running(sid):
                await self.execs.cancel(x["id"])
            await P.run(self.cfg, [self.cfg.podman, "rm", "-f", "-t", "5", s["container"]], timeout=60)
            if self.store.end_session(sid, state, reason):
                self.log("session_closed", session=sid, reason=reason)
        return self.view(self.store.session(sid))

    # ---- capacity ----
    def slice_memory_mb(self) -> int | None:
        import os
        try:
            uid = os.getuid()
            p = Path(f"/sys/fs/cgroup/user.slice/user-{uid}.slice/memory.current")
            return int(p.read_text()) // 1048576
        except (OSError, ValueError):
            return None

    def capacity(self) -> dict:
        problems = []
        free = disk_free_gb(Path(self.cfg.root))
        if free < self.cfg.disk_min_free_gb:
            problems.append(f"Disk space is low ({free:.0f} GB free, {self.cfg.disk_min_free_gb:.0f} GB needed).")
        if not self.egress_ok:
            problems.append(f"Egress policy not active: {self.egress_detail}")
        templates = [n for n, t in self.cfg.templates.items() if t.image in self.images]
        for n, t in self.cfg.templates.items():
            if t.image not in self.images:
                problems.append(f"Template {n} is not installed.")
        running = len(self.store.sessions(state="running"))
        reserved = self.reserved_mb()
        research_ok = bool(self.research and self.research.available() and self.egress_ok)
        if self.research and not self.research.available():
            problems.append("Research images are not installed.")
        return {"accepting": free >= self.cfg.disk_min_free_gb and running < self.cfg.max_running,
                "mem_limit_mb": self.cfg.mem_budget_mb, "mem_reserved_mb": reserved, "mem_used_mb": self.slice_memory_mb(),
                "running": running, "max_running": self.cfg.max_running, "execs_running": len(self.execs.running()),
                "max_execs": self.cfg.max_execs_total, "templates": templates, "egress": self.egress_ok,
                "search": research_ok, "fetch": research_ok,
                "browser": "browser" in templates and self.egress_ok,
                "disk_free_gb": round(free, 1), "disk_min_free_gb": self.cfg.disk_min_free_gb, "problems": problems}

    # ---- images ----
    async def refresh_images(self) -> None:
        r = await P.run(self.cfg, [self.cfg.podman, "images", "--format", "{{.Repository}}:{{.Tag}}"], timeout=30)
        if r.rc == 0:
            self.images = {ln.strip() for ln in r.out.splitlines() if ln.strip()}

    # ---- reaper ----
    async def reap(self) -> dict:
        """One pass: deadlines, idle sessions, dead/orphan containers, lost execs, quota runaways, egress policy."""
        stats = {"expired": 0, "idle": 0, "exited": 0, "lost": 0, "orphans": 0}
        now = time.time()
        await self.execs.reconcile()
        ok, detail = await asyncio.to_thread(netcheck.egress_policy_active, self.cfg)
        if not self.cfg.require_egress_policy:
            ok, detail = True, "not required (test configuration)"
        if self.egress_ok and not ok:
            self.log("egress_policy_lost", detail=detail)
        self.egress_ok, self.egress_detail = ok, detail
        r = await P.run(self.cfg, [self.cfg.podman, "ps", "-a", "--filter", "label=semechka.work=1", "--format",
                                   "{{json .}}"], timeout=30)
        containers: dict[str, dict] = {}
        if r.rc == 0:
            for ln in r.out.splitlines():
                try:
                    c = json.loads(ln)
                except ValueError:
                    continue
                names = c.get("Names") or []
                name = names[0] if isinstance(names, list) and names else str(names)
                containers[name] = c
        handled: set[str] = set()                          # containers of sessions this pass knew about
        for s in self.store.sessions(state="running"):
            handled.add(s["container"])
            c = containers.get(s["container"])
            if r.rc == 0 and c is None:
                await self.execs.reconcile()
                self.store.end_session(s["id"], "lost", "container_missing")
                stats["lost"] += 1
                self.log("session_lost", session=s["id"])
                continue
            if c is not None and str(c.get("State", "")).lower() not in ("running", "created", "configured", "initialized"):
                await self.close(s["id"], "container_exited", state="exited")
                stats["exited"] += 1
                continue
            if now > s["deadline"]:
                await self.close(s["id"], "deadline", state="expired")
                stats["expired"] += 1
                continue
            if s["network"] == "egress" and not self.egress_ok:
                await self.close(s["id"], "egress_policy_inactive", state="closed")
                continue
            busy = self.execs.running(s["id"])
            if not busy and now - s["last_used_at"] > self.cfg.idle_close_s:
                await self.close(s["id"], "idle", state="idle_closed")
                stats["idle"] += 1
                continue
            if busy:
                row = self.store.workspace(s["workspace"])
                if row and await self.usage(s["workspace"], max_age=60) > row["quota_mb"] * 1048576 * 1.25:
                    for x in busy:
                        await self.execs.cancel(x["id"])
                    self.log("quota_runaway_cancelled", session=s["id"], workspace=s["workspace"])
        known = handled | {s["container"] for s in self.store.sessions(state="running")}
        for name, c in containers.items():
            labels = c.get("Labels") or {}
            if labels.get("semechka.session") and name not in known:     # no session row: left from a crash or a purge
                await P.run(self.cfg, [self.cfg.podman, "rm", "-f", "-t", "2", name], timeout=60)
                stats["orphans"] += 1
                self.log("orphan_removed", container=name)
        if self.research is not None:
            await self.research.reap(self.egress_ok)
        self.execs.purge(now - self.cfg.closed_exec_retention_s)
        self.store.purge_sessions(now - self.cfg.closed_exec_retention_s)
        return stats
