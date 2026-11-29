"""Exec supervisor: one small process per exec, started in its own transient user unit (swx-<exec_id>).

Why a separate process: the exec must outlive a restart of the API service, and its output must be stored on the host
where the container cannot see or rewrite it. This process runs `podman exec -i` of the in-container wrapper
(/opt/semechka/xrun.py), copies stdout/stderr into a framed record log (offsets for streaming) plus plain tail files, and
writes exit.json atomically at the end. Cancel = the API creates the file `cancel` (polled) or the unit is stopped; the
process group inside the container then gets SIGTERM and, after the grace period, SIGKILL.

Stdlib only: it starts for every exec. Usage: python -m semechka_workhost.xsup <exec_dir>
"""
from __future__ import annotations

import json
import os
import signal
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

HDR = struct.Struct(">cI")


def utf8_cut(b: bytes) -> int:
    """Length of the longest prefix of b that does not end inside a UTF-8 sequence (holds back at most 3 bytes)."""
    n = len(b)
    for i in range(1, min(4, n) + 1):
        c = b[n - i]
        if c & 0xC0 == 0x80:
            continue
        if c & 0x80 == 0:
            return n
        need = 2 if c & 0xE0 == 0xC0 else 3 if c & 0xF0 == 0xE0 else 4 if c & 0xF8 == 0xF0 else 1
        return n if i >= need else n - i
    return n


class Output:
    def __init__(self, d: Path, cap: int):
        self.log = open(d / "log", "ab", buffering=0)
        self.files = {b"o": open(d / "stdout", "ab", buffering=0), b"e": open(d / "stderr", "ab", buffering=0)}
        self.pending = {b"o": b"", b"e": b""}
        self.total, self.cap, self.truncated = 0, cap, False
        self.lock = threading.Lock()

    def write(self, tag: bytes, data: bytes, final: bool = False) -> None:
        with self.lock:
            data = self.pending[tag] + data
            cut = len(data) if final else utf8_cut(data)
            data, self.pending[tag] = data[:cut], data[cut:]
            if not data:
                return
            room = self.cap - self.total
            if room <= 0:
                self.truncated = True
                return
            if len(data) > room:
                data, self.truncated = data[:room], True
            self.log.write(HDR.pack(tag, len(data)) + data)
            self.files[tag].write(data)
            self.total += len(data)

    def close(self) -> None:
        for t in (b"o", b"e"):
            self.write(t, b"", final=True)
        self.log.close()
        for f in self.files.values():
            f.close()


def _atomic_json(path: Path, obj: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w") as f:
        json.dump(obj, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _starttime(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return ""


def _oom_kills(path: str) -> int | None:
    if not path:
        return None
    try:
        for line in Path(path).read_text().splitlines():
            k, _, v = line.partition(" ")
            if k == "oom_kill":
                return int(v)
    except (OSError, ValueError):
        return None
    return None


def main(exec_dir: str) -> int:
    d = Path(exec_dir)
    spec = json.loads((d / "spec.json").read_text())
    stop = threading.Event()

    def on_signal(_sig, _frm):
        stop.set()
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, on_signal)
    started = time.time()
    _atomic_json(d / "meta.json", {"pid": os.getpid(), "starttime": _starttime(os.getpid()), "started": started})
    oom_before = _oom_kills(spec.get("memory_events", ""))
    req = spec["request"]
    base = [spec["podman"], "exec", "-i", "--user", spec["user"], "--workdir", req["cwd"], spec["container"],
            "python3", "-I", spec["xrun"]]
    out = Output(d, int(spec["max_output"]))
    penv = spec["podman_env"]
    try:
        p = subprocess.Popen(base + [spec["exec_id"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env=penv)
    except OSError as e:
        out.write(b"e", f"exec host: could not start the command ({type(e).__name__})\n".encode(), final=True)
        out.close()
        _atomic_json(d / "exit.json", {"exit_code": 125, "signal": None, "timed_out": False, "cancelled": False,
                                       "oom_killed": False, "ended": time.time(), "output_bytes": out.total,
                                       "truncated": out.truncated})
        return 0
    try:
        p.stdin.write((json.dumps({"argv": req["argv"], "env": req["env"], "cwd": req["cwd"], "timeout": req["timeout"],
                                   "grace": spec["kill_grace"]}) + "\n").encode())
        p.stdin.close()
    except (BrokenPipeError, OSError):
        pass

    def pump(stream, tag: bytes) -> None:
        while True:
            chunk = stream.read1(65536)
            if not chunk:
                return
            out.write(tag, chunk)
    pumps = [threading.Thread(target=pump, args=(p.stdout, b"o"), daemon=True),
             threading.Thread(target=pump, args=(p.stderr, b"e"), daemon=True)]
    for t in pumps:
        t.start()

    def in_container(sig: str) -> None:
        try:
            subprocess.run(base + ["--signal", spec["exec_id"], sig], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, env=penv, timeout=20, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass

    deadline = started + float(req["timeout"])
    grace = float(spec["kill_grace"])
    term_at = kill_at = None
    timed_out = cancelled = False
    while p.poll() is None:
        time.sleep(0.25)
        now = time.time()
        if term_at is None:
            if stop.is_set() or (d / "cancel").exists():
                cancelled = True
            elif now > deadline:
                timed_out = True
            if cancelled or timed_out:
                term_at = now
                in_container("TERM")
        elif kill_at is None and now > term_at + grace + 3:
            kill_at = now
            in_container("KILL")
        elif kill_at is not None and now > kill_at + 10:
            p.kill()                         # the wrapper could not be reached: give up on this client
    rc = p.wait()
    for t in pumps:
        t.join(5)
    out.close()
    oom_after = _oom_kills(spec.get("memory_events", ""))
    sig = rc - 128 if 128 < rc <= 128 + 64 else None
    oom = bool(oom_before is not None and oom_after is not None and oom_after > oom_before and rc == 137)
    _atomic_json(d / "exit.json", {"exit_code": rc, "signal": sig, "timed_out": timed_out, "cancelled": cancelled,
                                   "oom_killed": oom, "ended": time.time(), "output_bytes": out.total,
                                   "truncated": out.truncated})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
