"""API side of the workspace file helper (fsd.py): one long-lived helper process, requests strictly one at a time.

The helper is restarted when it dies or a request times out; a request in flight then fails with a safe error.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from . import podman as P
from .config import Config
from .paths import PathError

_UNAVAILABLE = PathError(503, "runtime_error", "The workspace file service is not available.")


class FsHelper:
    def __init__(self, cfg: Config, log):
        self.cfg, self.log = cfg, log
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()

    async def _start(self) -> asyncio.subprocess.Process:
        argv = [*self.cfg.fs_helper_prefix, self.cfg.python, "-s", "-B", "-m", "semechka_workhost.fsd",
                "--ws-root", str(self.cfg.ws_root), "--sock-dir", str(self.cfg.run_dir / "research"),
                "--owner", self.cfg.container_owner]
        env = {**P.env(self.cfg), "PYTHONPATH": str(Path(__file__).resolve().parent.parent)}   # this package only
        self._proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                          stderr=None, env=env, cwd="/", limit=1 << 20)
        return self._proc

    async def close(self) -> None:
        p, self._proc = self._proc, None
        if p and p.returncode is None:
            try:
                p.stdin.close()
                await asyncio.wait_for(p.wait(), 3)
            except (asyncio.TimeoutError, OSError, ProcessLookupError):
                try:
                    p.kill()
                except ProcessLookupError:
                    pass

    async def call(self, op: str, root: str = "", args: dict | None = None, data: bytes = b"") -> tuple[dict, bytes]:
        async with self._lock:
            for attempt in (1, 2):
                p = self._proc
                if p is not None and p.returncode is not None:
                    self.log("fs_helper_restart", op=op, error="exited", rc=p.returncode)
                if p is None or p.returncode is not None:
                    try:
                        p = await self._start()
                    except OSError:
                        raise _UNAVAILABLE from None
                try:
                    head = json.dumps({"op": op, "root": root, "args": args or {}, "size": len(data)}).encode() + b"\n"
                    p.stdin.write(head)
                    if data:
                        p.stdin.write(data)
                    await p.stdin.drain()
                    line = await asyncio.wait_for(p.stdout.readline(), self.cfg.fs_timeout_s)
                    if not line:
                        raise ConnectionError("helper exited")
                    resp = json.loads(line)
                    payload = await asyncio.wait_for(p.stdout.readexactly(int(resp.get("size", 0))), self.cfg.fs_timeout_s) \
                        if resp.get("size") else b""
                except (asyncio.TimeoutError, ConnectionError, BrokenPipeError, ValueError, asyncio.IncompleteReadError) as e:
                    self.log("fs_helper_restart", op=op, error=type(e).__name__)
                    await self.close()
                    if attempt == 1 and op in ("ping", "tree", "read", "usage"):   # safe to repeat
                        continue
                    raise PathError(503, "runtime_error", "The workspace file service failed; try again.") from None
                if not resp.get("ok"):
                    e = resp.get("error") or {}
                    raise PathError(int(e.get("status", 500)), str(e.get("code", "internal")), str(e.get("message", "File operation failed.")))
                return resp.get("result") or {}, payload
        raise _UNAVAILABLE


class RemoteWorkspace:
    """Same operations as paths.Workspace, run in the helper."""

    def __init__(self, fs: FsHelper, root: Path):
        self.fs, self.root = fs, str(root)

    async def tree(self, path: str, depth: int = 1, limit: int = 2000) -> tuple[list[dict], bool]:
        r, _ = await self.fs.call("tree", self.root, {"path": path, "depth": depth, "limit": limit})
        return r["entries"], r["truncated"]

    async def read(self, path: str, max_bytes: int) -> tuple[bytes, int, bool]:
        r, data = await self.fs.call("read", self.root, {"path": path, "max_bytes": max_bytes})
        return data, r["size"], r["truncated"]

    async def write(self, path: str, data: bytes) -> dict:
        return (await self.fs.call("write", self.root, {"path": path}, data))[0]

    async def delete(self, path: str) -> dict:
        return (await self.fs.call("delete", self.root, {"path": path}))[0]

    async def move(self, src: str, dst: str, overwrite: bool = False) -> dict:
        return (await self.fs.call("move", self.root, {"from": src, "to": dst, "overwrite": overwrite}))[0]

    async def usage_bytes(self) -> int:
        return int((await self.fs.call("usage", self.root))[0]["bytes"])

    async def remove_all(self) -> None:
        await self.fs.call("remove_all", self.root)

