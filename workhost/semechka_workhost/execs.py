"""Exec lifecycle on the API side: start (idempotent), status, cancel, streaming from the persisted record log, and
re-discovery after a restart. The work itself is done by xsup.py in its own unit; see that module for why.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import shutil
import struct
import subprocess
import time
from pathlib import Path

from . import podman as P
from .config import Config
from .paths import PathError
from .store import Store

HDR = struct.Struct(">cI")
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
IDEM_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
EXEC_ID = re.compile(r"^x-[0-9a-f]{24}$")
CWD_ROOTS = ("/work", "/tmp", "/home/work")
XRUN = "/opt/semechka/xrun.py"


def validate_request(cfg: Config, body: dict) -> dict:
    argv, shell = body.get("argv"), body.get("shell")
    if (argv is None) == (shell is None):
        raise PathError(400, "bad_request", "Give exactly one of argv or shell.")
    if argv is not None:
        if not isinstance(argv, list) or not 1 <= len(argv) <= 256 or not all(isinstance(a, str) and "\x00" not in a
                                                                              and len(a) <= 100_000 for a in argv):
            raise PathError(400, "bad_request", "argv must be a list of 1-256 strings.")
    else:
        if not isinstance(shell, str) or not shell.strip() or len(shell) > 100_000 or "\x00" in shell:
            raise PathError(400, "bad_request", "shell must be a non-empty command of at most 100,000 characters.")
        argv = ["/bin/bash", "-c", shell]
    cwd = body.get("cwd") or "/work"
    norm = os.path.normpath(cwd) if isinstance(cwd, str) else ""
    if not isinstance(cwd, str) or not norm.startswith("/") or not any(norm == r or norm.startswith(r + "/") for r in CWD_ROOTS):
        raise PathError(400, "bad_request", "cwd must be inside /work, /tmp or /home/work.")
    env = body.get("env") or {}
    if not isinstance(env, dict) or len(env) > 64 or not all(isinstance(k, str) and ENV_NAME.match(k) and isinstance(v, str)
                                                            and len(v) <= 8192 and "\x00" not in v for k, v in env.items()):
        raise PathError(400, "bad_request", "env must map up to 64 variable names to strings (at most 8192 characters).")
    t = body.get("timeout_s", cfg.exec_timeout_default)
    if not isinstance(t, (int, float)) or t < 1:
        raise PathError(400, "bad_request", "timeout_s must be a positive number.")
    key = body.get("idempotency_key")
    if key is not None and (not isinstance(key, str) or not IDEM_RE.match(key)):
        raise PathError(400, "bad_request", "idempotency_key may only use letters, digits and _.:- (1-128).")
    return {"argv": argv, "cwd": norm, "env": env, "timeout": int(min(t, cfg.exec_timeout_max)), "key": key}


def cmd_hash(req: dict) -> str:
    return hashlib.sha256(json.dumps({k: req[k] for k in ("argv", "cwd", "env", "timeout")}, sort_keys=True).encode()).hexdigest()


def _proc_alive(pid: int, starttime: str) -> bool:
    try:
        st = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    fields = st.rsplit(")", 1)[1].split()
    return fields[19] == starttime and fields[0] != "Z"


def read_records(path: Path, offset: int, max_bytes: int = 256 * 1024) -> tuple[list[tuple[str, str, int]], int]:
    """Complete records from offset: [(stream, text, next_offset)], new offset. A partial record at the end waits."""
    out: list[tuple[str, str, int]] = []
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            buf = f.read(max_bytes + HDR.size + 65536)
    except FileNotFoundError:
        return out, offset
    pos = 0
    while pos + HDR.size <= len(buf):
        tag, ln = HDR.unpack_from(buf, pos)
        if tag not in (b"o", b"e") or ln > 65536 + 4:
            raise PathError(400, "bad_offset", "That offset is not a record boundary of this exec's output.")
        end = pos + HDR.size + ln
        if end > len(buf):
            break
        out.append(("stdout" if tag == b"o" else "stderr", buf[pos + HDR.size:end].decode("utf-8", "replace"), offset + end))
        pos = end
        if pos >= max_bytes:
            break
    return out, offset + pos


def _tail(path: Path, n: int) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - n))
            b = f.read(n)
    except FileNotFoundError:
        return ""
    if size > n:  # drop a leading partial UTF-8 sequence
        i = 0
        while i < min(4, len(b)) and b[i] & 0xC0 == 0x80:
            i += 1
        b = b[i:]
    return b.decode("utf-8", "replace")


class ExecManager:
    def __init__(self, cfg: Config, store: Store, log):
        self.cfg, self.store, self.log = cfg, store, log
        self._lock = asyncio.Lock()
        self._forked: dict[str, subprocess.Popen] = {}     # launcher "fork" (tests): reap our children

    def dir(self, xid: str) -> Path:
        return self.cfg.exec_dir / xid

    # ---- start ----
    async def start(self, session: dict, body: dict) -> dict:
        req = validate_request(self.cfg, body)
        h = cmd_hash(req)
        async with self._lock:
            if req["key"]:
                x = self.store.exec_by_key(session["id"], req["key"])
                if x:
                    if x["cmd_hash"] != h:
                        raise PathError(409, "idempotency_conflict", "This idempotency key was used for a different command.")
                    return {"exec_id": x["id"], "existing": True, "state": self.refresh(x)["state"]}
            if len(self.running(session["id"])) >= self.cfg.max_execs_per_session:
                raise PathError(503, "capacity", "This session already runs the maximum number of commands.")
            if len(self.running()) >= self.cfg.max_execs_total:
                raise PathError(503, "capacity", "The execution host runs the maximum number of commands.")
            xid = "x-" + secrets.token_hex(12)
            d = self.dir(xid)
            d.mkdir(mode=0o700)
            spec = {"exec_id": xid, "podman": self.cfg.podman, "container": session["container"], "user": P.CONTAINER_USER,
                    "xrun": XRUN, "memory_events": f"/sys/fs/cgroup{session['cgroup']}/memory.events" if session.get("cgroup") else "",
                    "request": {"argv": req["argv"], "env": req["env"], "cwd": req["cwd"], "timeout": req["timeout"]},
                    "max_output": self.cfg.exec_output_max, "kill_grace": self.cfg.exec_kill_grace_s,
                    "podman_env": P.env(self.cfg)}
            (d / "spec.json").write_text(json.dumps(spec))
            os.chmod(d / "spec.json", 0o600)
            self.store.add_exec({"id": xid, "session": session["id"], "idem_key": req["key"], "cmd_hash": h,
                                 "timeout_s": req["timeout"], "started": time.time()})
            try:
                await self._launch(xid, req["timeout"])
            except Exception as e:  # noqa: BLE001 - recorded as an exit so the caller sees a finished, failed exec
                self.log("exec_launch_failed", exec_id=xid, error=type(e).__name__)
                self._write_exit(xid, 125)
            self.store.touch_session(session["id"])
            self.log("exec_started", exec_id=xid, session=session["id"], timeout_s=req["timeout"], argc=len(req["argv"]))
            return {"exec_id": xid, "existing": False, "state": "running"}

    async def _launch(self, xid: str, timeout: int) -> None:
        d = self.dir(xid)
        pyenv = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8"}
        if os.environ.get("PYTHONPATH"):
            pyenv["PYTHONPATH"] = os.environ["PYTHONPATH"]
        cmd = [self.cfg.python, "-m", "semechka_workhost.xsup", str(d)]
        if self.cfg.launcher == "fork":
            self._forked[xid] = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                 stderr=open(d / "xsup.err", "wb"), env={**P.env(self.cfg), **pyenv},
                                                 start_new_session=True)
        else:
            setenv = []
            for k, v in pyenv.items():
                setenv += ["--setenv", f"{k}={v}"]
            r = await P.run(self.cfg, [self.cfg.systemd_run, "--user", "--quiet", "--collect", "--unit", f"swx-{xid}",
                                       "--description", f"Semechka Work exec {xid}", "-p", "KillMode=mixed",
                                       "-p", "TimeoutStopSec=40", "-p", f"RuntimeMaxSec={timeout + 180}", *setenv, *cmd],
                            timeout=30)
            if r.rc != 0:
                raise RuntimeError("systemd-run failed")
        for _ in range(100):  # the supervisor announces itself within a second or two
            if (d / "meta.json").exists() or (d / "exit.json").exists():
                return
            await asyncio.sleep(0.1)
        raise RuntimeError("supervisor did not start")

    def _write_exit(self, xid: str, code: int) -> None:
        p = self.dir(xid) / "exit.json"
        if not p.exists():
            p.write_text(json.dumps({"exit_code": code, "signal": None, "timed_out": False, "cancelled": False,
                                     "oom_killed": False, "ended": time.time(), "output_bytes": 0, "truncated": False}))

    # ---- state ----
    def running(self, session: str | None = None) -> list[dict]:
        return [x for x in self.store.execs(state="running", session=session) if self.refresh(x)["state"] == "running"]

    def refresh(self, x: dict) -> dict:
        """Bring the row up to date from the exec directory: done (exit.json), still running (live supervisor), or lost."""
        if x["state"] != "running":
            return x
        d = self.dir(x["id"])
        p = self._forked.get(x["id"])
        if p is not None:
            p.poll()
        ex = d / "exit.json"
        if ex.exists():
            try:
                e = json.loads(ex.read_text())
                self.store.finish_exec(x["id"], "done", e.get("exit_code"), e.get("ended"))
                self._forked.pop(x["id"], None)
                return {**x, "state": "done", "exit_code": e.get("exit_code"), "ended": e.get("ended")}
            except (OSError, ValueError):
                pass
        meta = d / "meta.json"
        if meta.exists():
            try:
                m = json.loads(meta.read_text())
                if _proc_alive(int(m["pid"]), str(m["starttime"])):
                    return x
            except (OSError, ValueError, KeyError):
                pass
            if ex.exists():  # finished between the two checks
                return self.refresh(x)
        elif time.time() - x["started"] < 15:
            return x
        self.store.finish_exec(x["id"], "lost", None, time.time())
        self._forked.pop(x["id"], None)
        self.log("exec_lost", exec_id=x["id"], session=x["session"])
        return {**x, "state": "lost"}

    def status(self, xid: str, tail: int = 16384) -> dict:
        x = self._get(xid)
        x = self.refresh(x)
        d = self.dir(xid)
        e: dict = {}
        if x["state"] == "done":
            try:
                e = json.loads((d / "exit.json").read_text())
            except (OSError, ValueError):
                e = {}
        tail = max(1, min(int(tail), 262144))
        out_bytes = e.get("output_bytes")
        if out_bytes is None:
            out_bytes = sum((d / n).stat().st_size for n in ("stdout", "stderr") if (d / n).exists())
        return {"exec_id": xid, "session": x["session"], "state": x["state"], "exit_code": x.get("exit_code"),
                "signal": e.get("signal"), "timed_out": bool(e.get("timed_out")), "cancelled": bool(e.get("cancelled")),
                "oom_killed": bool(e.get("oom_killed")), "stdout_tail": _tail(d / "stdout", tail),
                "stderr_tail": _tail(d / "stderr", tail), "truncated": bool(e.get("truncated")) or out_bytes >= self.cfg.exec_output_max,
                "output_bytes": out_bytes, "started": x["started"], "ended": x.get("ended")}

    def _get(self, xid: str) -> dict:
        if not isinstance(xid, str) or not EXEC_ID.match(xid):
            raise PathError(404, "not_found", "No such exec.")
        x = self.store.exec(xid)
        if not x:
            raise PathError(404, "not_found", "No such exec.")
        return x

    # ---- cancel ----
    async def cancel(self, xid: str, *, container: str | None = None) -> dict:
        x = self.refresh(self._get(xid))
        if x["state"] == "running":
            (self.dir(xid) / "cancel").touch()
            self.log("exec_cancel", exec_id=xid)
        elif x["state"] == "lost" and container:
            await self.kill_in_container(xid, container)
        return {"exec_id": xid, "state": x["state"]}

    async def kill_in_container(self, xid: str, container: str) -> None:
        """For an exec whose supervisor is gone: end whatever is left of it inside the container."""
        await P.run(self.cfg, [self.cfg.podman, "exec", "--user", P.CONTAINER_USER, container, "python3", "-I", XRUN,
                               "--signal", xid, "KILL"], timeout=20)

    # ---- streaming ----
    async def stream(self, xid: str, offset: int, shutting_down: asyncio.Event, max_s: float = 1800):
        """SSE frames (bytes). Ends with an 'end' event once the exec is no longer running and all output was sent."""
        self._get(xid)
        log = self.dir(xid) / "log"
        if offset < 0:
            raise PathError(400, "bad_offset", "The offset must be 0 or an id this stream sent.")
        read_records(log, offset, 1)  # validates the boundary before the response starts
        t0 = last_ka = time.monotonic()
        while not shutting_down.is_set():
            recs, offset_new = read_records(log, offset)
            for stream, text, nxt in recs:
                data = json.dumps({"offset": offset, "next": nxt, "stream": stream, "text": text})
                yield f"event: output\nid: {nxt}\ndata: {data}\n\n".encode()
                offset = nxt
            if recs:
                continue
            st = self.refresh(self._get(xid))
            if st["state"] != "running":
                recs, _ = read_records(log, offset)
                if not recs:
                    body = self.status(xid, 1)
                    body.pop("stdout_tail", None)
                    body.pop("stderr_tail", None)
                    yield f"event: end\ndata: {json.dumps(body)}\n\n".encode()
                    return
                continue
            now = time.monotonic()
            if now - t0 > max_s:
                return
            if now - last_ka > 15:
                last_ka = now
                yield b": ka\n\n"
            await asyncio.sleep(0.25)

    # ---- housekeeping ----
    async def reconcile(self) -> None:
        for x in self.store.execs(state="running"):
            self.refresh(x)

    def purge(self, older_than: float) -> int:
        n = 0
        for x in self.store.execs():
            if x["state"] != "running" and (x.get("ended") or x["started"]) < older_than:
                shutil.rmtree(self.dir(x["id"]), ignore_errors=True)
                self.store.delete_exec(x["id"])
                n += 1
        return n

