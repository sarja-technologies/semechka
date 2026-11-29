"""Workspace file helper: the only part of the workhost that touches workspace contents.

Why a separate process: session containers run as container uid 1000, which the rootless user namespace maps to a
subordinate host uid, NOT to workrun (the account that holds the TLS and signing keys). Files the container creates are
therefore owned by that subordinate uid, which workrun cannot read or change directly. This helper runs inside the same
user namespace (`podman unshare`), where it has the rights over the mapped ids it needs, and does every workspace file
operation with the fd-walking code in paths.py (no symlink followed, no special file read). Files and directories it
creates are handed to the container user so commands in the container can change them.

Protocol on stdin/stdout, strictly one request at a time:
  request : one JSON line {"op", "root", "args", "size"} followed by `size` raw bytes (file data for "write")
  response: one JSON line {"ok": true, "result", "size"} + `size` raw bytes (file data for "read"),
            or {"ok": false, "error": {"status", "code", "message"}}
Only directories under the roots given on the command line are accepted.

Usage: python -m semechka_workhost.fsd --ws-root DIR --sock-dir DIR [--owner UID:GID]
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from pathlib import Path

from .paths import DIR_FLAGS, PathError, Workspace, create_ws_dir

MAX_DATA = 80 * 1024 * 1024


def _owner(spec: str) -> tuple[int, int] | None:
    if not spec:
        return None
    u, _, g = spec.partition(":")
    return int(u), int(g or u)


class Helper:
    def __init__(self, ws_root: Path, sock_dir: Path, owner: tuple[int, int] | None):
        self.ws_root, self.sock_dir = ws_root.resolve(), sock_dir
        # chown only works where we hold the rights (inside the user namespace); a plain run (tests) leaves owners alone
        self.owner = owner if owner and os.geteuid() == 0 else None

    def _ws(self, root: str) -> Workspace:
        p = Path(root)
        if not p.is_absolute() or p.resolve() != p or p.parent.parent != self.ws_root:
            raise PathError(400, "bad_request", "Not a workspace directory.")
        return Workspace(p, owner=self.owner)

    def handle(self, op: str, root: str, args: dict, data: bytes) -> tuple[object, bytes]:
        if op == "ping":
            return {"pong": True, "uid": os.geteuid(), "owner": self.owner}, b""
        if op == "mkws":
            p = create_ws_dir(self.ws_root, args["instance"], args["ws"], owner=self.owner)
            return {"path": str(p)}, b""
        if op == "sockdir":
            # the research daemon (container uid 1000) creates its socket here; workrun only needs to reach it (x bit)
            d = self.sock_dir
            try:
                os.mkdir(d, 0o711)
            except FileExistsError:
                pass
            st = os.lstat(d)
            if not stat.S_ISDIR(st.st_mode):
                raise PathError(500, "internal", "The socket directory is not a directory.")
            fd = os.open(d, DIR_FLAGS)
            try:
                if self.owner:
                    os.fchown(fd, *self.owner)
                os.fchmod(fd, 0o711)
            finally:
                os.close(fd)
            return {"path": str(d)}, b""
        w = self._ws(root)
        if op == "tree":
            entries, truncated = w.tree(args.get("path", ""), int(args.get("depth", 1)), int(args.get("limit", 2000)))
            return {"entries": entries, "truncated": truncated}, b""
        if op == "read":
            body, size, truncated = w.read(args["path"], int(args["max_bytes"]))
            return {"size": size, "truncated": truncated}, body
        if op == "write":
            return w.write(args["path"], data), b""
        if op == "delete":
            return w.delete(args["path"]), b""
        if op == "move":
            return w.move(args["from"], args["to"], bool(args.get("overwrite", False))), b""
        if op == "usage":
            return {"bytes": w.usage_bytes()}, b""
        if op == "remove_all":
            w.remove_all()
            return {"removed": True}, b""
        raise PathError(400, "bad_request", "Unknown file operation.")


def _read_exact(f, n: int) -> bytes:
    chunks, got = [], 0
    while got < n:
        b = f.read(n - got)
        if not b:
            raise EOFError
        chunks.append(b)
        got += len(b)
    return b"".join(chunks)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ws-root", required=True)
    ap.add_argument("--sock-dir", required=True)
    ap.add_argument("--owner", default="")
    a = ap.parse_args(argv)
    os.umask(0o022)       # files 0644 / dirs 0755 for the container user; the parents stay 0700 (workrun only)
    h = Helper(Path(a.ws_root), Path(a.sock_dir), _owner(a.owner))
    rin, rout = sys.stdin.buffer, sys.stdout.buffer
    while True:
        line = rin.readline()
        if not line:
            return 0
        try:
            req = json.loads(line)
            size = int(req.get("size", 0))
            if not 0 <= size <= MAX_DATA:
                raise PathError(413, "too_large", "Too much data.")
            data = _read_exact(rin, size) if size else b""
        except EOFError:
            return 0
        except (ValueError, PathError):
            return 2                        # framing is broken: the caller restarts the helper
        try:
            result, payload = h.handle(str(req.get("op")), str(req.get("root", "")), req.get("args") or {}, data)
            head = {"ok": True, "result": result, "size": len(payload)}
        except PathError as e:
            head, payload = {"ok": False, "error": {"status": e.status, "code": e.code, "message": e.message}}, b""
        except (KeyError, TypeError, ValueError):
            head, payload = {"ok": False, "error": {"status": 400, "code": "bad_request", "message": "Bad file request."}}, b""
        except OSError as e:
            head, payload = {"ok": False, "error": {"status": 500, "code": "internal",
                                                    "message": f"File operation failed ({type(e).__name__})."}}, b""
        rout.write(json.dumps(head).encode() + b"\n" + payload)
        rout.flush()


if __name__ == "__main__":
    sys.exit(main())
