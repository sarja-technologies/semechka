"""Workspace directories and file operations that cannot escape them.

Commands in the containers write into these directories, so anything in them may be hostile: symlinks to the service's
key files, FIFOs, swapped directories. (The operations run in the workspace file helper, fsd.py, inside the rootless user
namespace; see there for why.) Every operation therefore walks the path one
component at a time from a directory file descriptor with O_NOFOLLOW (no symlink is ever followed, no TOCTOU between a
check and the use), refuses non-regular files, and writes through a temporary file plus an atomic rename.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import stat
from pathlib import Path

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
INSTANCE_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
TMP_PREFIX = ".wh-tmp-"


class PathError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def check_id(value: str, what: str = "workspace") -> str:
    if not isinstance(value, str) or not ID_RE.match(value):
        raise PathError(400, "bad_request", f"The {what} id may only contain letters, digits, '_' and '-' (1-64).")
    return value


def check_instance(value: str) -> str:
    if not isinstance(value, str) or not INSTANCE_RE.match(value):
        raise PathError(400, "bad_request", "The instance name may only contain letters, digits, '_' and '-' (1-32).")
    return value


def split_rel(path: str, *, allow_root: bool = False) -> list[str]:
    """Validate a workspace-relative path and return its components ([] = the workspace root)."""
    if not isinstance(path, str) or "\x00" in path or len(path.encode()) > 1024:
        raise PathError(400, "bad_request", "The path is not valid.")
    p = path
    if p == "/work" or p.startswith("/work/"):
        p = p[len("/work"):]
        p = p.lstrip("/")
    elif p.startswith("/"):
        raise PathError(400, "bad_request", "Paths are relative to the workspace (or start with /work/).")
    parts = [c for c in p.split("/") if c not in ("", ".")]
    for c in parts:
        if c == ".." or len(c.encode()) > 255:
            raise PathError(400, "bad_request", "The path may not contain '..' or overly long names.")
    if not parts and not allow_root:
        raise PathError(400, "bad_request", "A file path is required.")
    return parts


def ws_dir(ws_root: Path, instance: str, ws: str) -> Path:
    """The workspace directory, verified to be a real directory under ws_root (no symlink anywhere on the way)."""
    check_instance(instance)
    check_id(ws)
    p = ws_root / instance / ws
    root = ws_root.resolve()
    real = p.resolve()
    if real != p or not real.is_relative_to(root):
        raise PathError(500, "internal", "The workspace directory is not where it should be.")
    return p


def create_ws_dir(ws_root: Path, instance: str, ws: str, owner: tuple[int, int] | None = None) -> Path:
    """Create <ws_root>/<instance>/<ws>. The instance directory stays private to the service; the workspace directory
    itself (the container's /work) is handed to the container user when an owner is given."""
    p = ws_root / check_instance(instance) / check_id(ws)
    for d in (ws_root / instance, p):
        try:
            os.mkdir(d, 0o700)
        except FileExistsError:
            pass
        st = os.lstat(d)
        if not stat.S_ISDIR(st.st_mode):
            raise PathError(500, "internal", "The workspace directory is not a directory.")
    if owner:
        fd = os.open(p, DIR_FLAGS)
        try:
            os.fchown(fd, *owner)
        finally:
            os.close(fd)
    return ws_dir(ws_root, instance, ws)


class Workspace:
    def __init__(self, root: Path, owner: tuple[int, int] | None = None):
        self.root = root
        self.owner = owner          # (uid, gid) that new files and directories get, so the container user can change them

    # ---- fd walking ----
    def _open_root(self) -> int:
        return os.open(self.root, DIR_FLAGS)

    def _open_dir(self, parts: list[str], *, create: bool = False) -> int:
        """fd of the directory parts[...] (relative to the root), never following a symlink."""
        fd = self._open_root()
        try:
            for c in parts:
                try:
                    try:
                        nfd = os.open(c, DIR_FLAGS, dir_fd=fd)
                    except FileNotFoundError:
                        if not create:
                            raise PathError(404, "not_found", "No such directory in the workspace.") from None
                        try:
                            os.mkdir(c, 0o755, dir_fd=fd)
                        except FileExistsError:
                            pass
                        nfd = os.open(c, DIR_FLAGS, dir_fd=fd)
                        if self.owner:
                            os.fchown(nfd, *self.owner)
                except OSError as e:
                    # ELOOP: a symlink; ENOTDIR: a file in the way
                    raise PathError(400, "bad_request", "A part of the path is not a plain directory.") from e
                os.close(fd)
                fd = nfd
            return fd
        except BaseException:
            os.close(fd)
            raise

    # ---- operations ----
    def tree(self, path: str, depth: int = 1, limit: int = 2000) -> tuple[list[dict], bool]:
        parts = split_rel(path, allow_root=True)
        fd = self._open_dir(parts)
        out: list[dict] = []
        truncated = False

        def walk(dfd: int, prefix: str, level: int) -> None:
            nonlocal truncated
            with os.scandir(dfd) as it:
                entries = sorted(it, key=lambda e: e.name)
            for e in entries:
                if len(out) >= limit:
                    truncated = True
                    return
                if e.name.startswith(TMP_PREFIX):
                    continue
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                rel = f"{prefix}{e.name}"
                if stat.S_ISDIR(st.st_mode):
                    out.append({"path": rel, "kind": "dir", "size": 0, "mtime": st.st_mtime})
                    if level < depth:
                        try:
                            sub = os.open(e.name, DIR_FLAGS, dir_fd=dfd)
                        except OSError:
                            continue
                        try:
                            walk(sub, rel + "/", level + 1)
                        finally:
                            os.close(sub)
                elif stat.S_ISREG(st.st_mode):
                    out.append({"path": rel, "kind": "file", "size": st.st_size, "mtime": st.st_mtime})
                # symlinks, fifos, sockets, devices: not listed
        try:
            walk(fd, "/".join(parts) + "/" if parts else "", 1)
        finally:
            os.close(fd)
        return out, truncated

    def read(self, path: str, max_bytes: int) -> tuple[bytes, int, bool]:
        parts = split_rel(path)
        dfd = self._open_dir(parts[:-1])
        try:
            try:
                fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dfd)
            except FileNotFoundError:
                raise PathError(404, "not_found", "No such file in the workspace.") from None
            except OSError as e:
                raise PathError(400, "bad_request", "That path is not a plain file.") from e
        finally:
            os.close(dfd)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise PathError(400, "bad_request", "That path is not a plain file.")
            chunks, got = [], 0
            while got < max_bytes:
                b = os.read(fd, min(1 << 20, max_bytes - got))
                if not b:
                    break
                chunks.append(b)
                got += len(b)
            data = b"".join(chunks)
            return data, st.st_size, st.st_size > len(data)
        finally:
            os.close(fd)

    def write(self, path: str, data: bytes) -> dict:
        parts = split_rel(path)
        if parts[-1].startswith(TMP_PREFIX):
            raise PathError(400, "bad_request", "That file name is reserved.")
        dfd = self._open_dir(parts[:-1], create=True)
        tmp = f"{TMP_PREFIX}{secrets.token_hex(8)}"
        try:
            try:
                cur = os.stat(parts[-1], dir_fd=dfd, follow_symlinks=False)
            except FileNotFoundError:
                cur = None
            if cur is not None and not stat.S_ISREG(cur.st_mode):
                raise PathError(409, "conflict", "A directory, link or special file already has that name.")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644, dir_fd=dfd)
            try:
                if self.owner:
                    os.fchown(fd, *self.owner)
                view = memoryview(data)
                while view:
                    n = os.write(fd, view)
                    view = view[n:]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, parts[-1], src_dir_fd=dfd, dst_dir_fd=dfd)
            tmp = ""
        finally:
            if tmp:
                try:
                    os.unlink(tmp, dir_fd=dfd)
                except OSError:
                    pass
            os.close(dfd)
        return {"path": "/".join(parts), "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}

    def delete(self, path: str) -> dict:
        parts = split_rel(path)
        dfd = self._open_dir(parts[:-1])
        try:
            try:
                st = os.stat(parts[-1], dir_fd=dfd, follow_symlinks=False)
            except FileNotFoundError:
                raise PathError(404, "not_found", "No such file in the workspace.") from None
            if stat.S_ISDIR(st.st_mode):
                shutil.rmtree(parts[-1], dir_fd=dfd)       # fd-based, does not follow symlinks (avoids_symlink_attacks)
                kind = "dir"
            else:
                os.unlink(parts[-1], dir_fd=dfd)           # removes a symlink itself, never its target
                kind = "file"
        finally:
            os.close(dfd)
        return {"path": "/".join(parts), "deleted": True, "kind": kind}

    def move(self, src: str, dst: str, overwrite: bool = False) -> dict:
        sp, dp = split_rel(src), split_rel(dst)
        if dp[:len(sp)] == sp:
            raise PathError(400, "bad_request", "A folder cannot be moved into itself.")
        sfd = self._open_dir(sp[:-1])
        try:
            dfd = self._open_dir(dp[:-1], create=True)
            try:
                try:
                    os.stat(sp[-1], dir_fd=sfd, follow_symlinks=False)
                except FileNotFoundError:
                    raise PathError(404, "not_found", "No such file in the workspace.") from None
                try:
                    dst_st = os.stat(dp[-1], dir_fd=dfd, follow_symlinks=False)
                except FileNotFoundError:
                    dst_st = None
                if dst_st is not None:
                    if not overwrite:
                        raise PathError(409, "conflict", "The destination already exists.")
                    if stat.S_ISDIR(dst_st.st_mode):
                        raise PathError(409, "conflict", "The destination is a folder.")
                os.rename(sp[-1], dp[-1], src_dir_fd=sfd, dst_dir_fd=dfd)
            finally:
                os.close(dfd)
        finally:
            os.close(sfd)
        return {"from": "/".join(sp), "to": "/".join(dp)}

    def usage_bytes(self) -> int:
        """Allocated bytes under the root, walking by fd (never into symlinks)."""
        total = 0

        def walk(dfd: int) -> None:
            nonlocal total
            with os.scandir(dfd) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    total += st.st_blocks * 512
                    if stat.S_ISDIR(st.st_mode):
                        try:
                            sub = os.open(e.name, DIR_FLAGS, dir_fd=dfd)
                        except OSError:
                            continue
                        try:
                            walk(sub)
                        finally:
                            os.close(sub)
        fd = self._open_root()
        try:
            walk(fd)
        finally:
            os.close(fd)
        return total

    def remove_all(self) -> None:
        parent, name = self.root.parent, self.root.name
        pfd = os.open(parent, DIR_FLAGS)
        try:
            shutil.rmtree(name, dir_fd=pfd)
        except FileNotFoundError:
            pass
        finally:
            os.close(pfd)


def disk_free_gb(path: Path) -> float:
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize / 1e9
