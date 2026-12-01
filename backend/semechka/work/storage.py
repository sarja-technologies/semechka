"""Blob storage for Semechka Work: a small provider interface and the local-disk provider.

Why an interface: knowledge sources, artifacts and (later) research snapshots must be movable to the Endo NAS without touching
the database or the callers. The database therefore stores only a *reference* (`ref`), never a path, and a ref says nothing
about which provider holds the bytes.

Logical keys and refs
  key  = "<kind>/<scope_id>/<name...>", kind in {"wp", "org"}: "wp/<profile_id>/sources/<source_id>",
         "wp/<profile_id>/artifacts/<artifact_id>". Callers choose keys; they never contain a provider, host or path.
  ref  = "<kind>/<scope_id>/<address>" where address = HMAC-SHA256(scope key, key || NUL || sha256(plaintext)), hex.
         The address is content-addressed (same key + same bytes = same blob, so `put` is idempotent) yet useless to anyone
         without the instance's master key, and two keys never share a blob, so `delete` needs no reference counting.

Encryption: bytes are sealed with the vault (AES-GCM) under the purpose `<kind>:<scope_id>:blob`, bound to the address. A
profile's blobs cannot be opened with another profile's purpose; the provider only ever holds ciphertext.

Moving to Endo (phase two): implement `StorageProvider` for a mounted NAS path (same `LocalStorage` code with a root on the mount
plus a sentinel file check so a missing mount never writes to the root disk) or an object store, keep refs as they are, copy blobs
with `get` then `put`-by-address, verify, and switch `get_storage`. Nothing in the database changes. Keep `master.key` and the
SQLite database on local disk.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

_ID = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_ADDR = re.compile(r"^[0-9a-f]{64}$")
_KINDS = ("wp", "org")
_OVERHEAD = 4 + 12 + 16     # "SMA1" + nonce + GCM tag (vault.encrypt_bytes)
MAX_BLOB = 200 * 1024 * 1024


class StorageError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


@dataclass(frozen=True)
class BlobStat:
    size: int          # plaintext bytes
    mtime: float


@runtime_checkable
class StorageProvider(Protocol):
    def put(self, key: str, data: bytes) -> str: ...
    def get(self, ref: str) -> bytes: ...
    def delete(self, ref: str) -> None: ...
    def exists(self, ref: str) -> bool: ...
    def stat(self, ref: str) -> BlobStat | None: ...
    def purge_scope(self, scope: str) -> int: ...      # scope = "wp/<profile_id>" or "org/<org_id>"; returns blobs removed


def _split_key(key: str) -> tuple[str, str]:
    parts = key.split("/")
    if len(parts) < 3 or parts[0] not in _KINDS or not _ID.match(parts[1]) or not all(_ID.match(p) for p in parts[2:]):
        raise StorageError("bad_key", "Invalid storage key.")
    return parts[0], parts[1]


def _split_ref(ref: str) -> tuple[str, str, str]:
    parts = ref.split("/")
    if len(parts) != 3 or parts[0] not in _KINDS or not _ID.match(parts[1]) or not _ADDR.match(parts[2]):
        raise StorageError("bad_ref", "Invalid storage reference.")
    return parts[0], parts[1], parts[2]


def purpose(kind: str, scope_id: str) -> str:
    return f"{kind}:{scope_id}:blob"


class LocalStorage:
    """Encrypted blobs under <root>/<kind>/<scope_id>/<aa>/<bb>/<address> (two-level fan-out)."""

    def __init__(self, root: Path, vault):
        self.root, self.vault = Path(root), vault

    def _path(self, kind: str, scope_id: str, addr: str) -> Path:
        p = (self.root / kind / scope_id / addr[:2] / addr[2:4] / addr).resolve()
        if not str(p).startswith(str(self.root.resolve()) + os.sep):
            raise StorageError("bad_ref", "Invalid storage reference.")
        return p

    def put(self, key: str, data: bytes) -> str:
        if not isinstance(data, (bytes, bytearray)):
            raise StorageError("bad_data", "Blob data must be bytes.")
        if len(data) > MAX_BLOB:
            raise StorageError("too_large", f"Blobs are limited to {MAX_BLOB // 1048576} MB.")
        kind, scope_id = _split_key(key)
        purp = purpose(kind, scope_id)
        addr = hmac.new(self.vault.key_for(purp), key.encode() + b"\0" + hashlib.sha256(data).hexdigest().encode(),
                        hashlib.sha256).hexdigest()
        p = self._path(kind, scope_id, addr)
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            blob = self.vault.encrypt_bytes(bytes(data), purp, addr)
            tmp = p.with_name(p.name + ".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(blob)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, p)
        return f"{kind}/{scope_id}/{addr}"

    def get(self, ref: str) -> bytes:
        kind, scope_id, addr = _split_ref(ref)
        try:
            raw = self._path(kind, scope_id, addr).read_bytes()
        except FileNotFoundError:
            raise StorageError("missing", "The stored file is missing.") from None
        try:
            return self.vault.decrypt_bytes(raw, purpose(kind, scope_id), addr)
        except Exception:
            raise StorageError("corrupt", "The stored file could not be opened.") from None

    def delete(self, ref: str) -> None:
        kind, scope_id, addr = _split_ref(ref)
        self._path(kind, scope_id, addr).unlink(missing_ok=True)

    def exists(self, ref: str) -> bool:
        kind, scope_id, addr = _split_ref(ref)
        return self._path(kind, scope_id, addr).is_file()

    def stat(self, ref: str) -> BlobStat | None:
        kind, scope_id, addr = _split_ref(ref)
        try:
            st = self._path(kind, scope_id, addr).stat()
        except FileNotFoundError:
            return None
        return BlobStat(max(0, st.st_size - _OVERHEAD), st.st_mtime)

    def purge_scope(self, scope: str) -> int:
        parts = scope.split("/")
        if len(parts) != 2 or parts[0] not in _KINDS or not _ID.match(parts[1]):
            raise StorageError("bad_key", "Invalid storage scope.")
        d = (self.root / parts[0] / parts[1]).resolve()
        if not str(d).startswith(str(self.root.resolve()) + os.sep) or not d.is_dir():
            return 0
        n = sum(1 for _ in d.rglob("*") if _.is_file())
        shutil.rmtree(d, ignore_errors=True)
        return n


def get_storage(st) -> StorageProvider:
    """The provider for this instance (one per process). Local disk under <data_dir>/work2/blobs."""
    prov = st.__dict__.get("work2_storage")
    if prov is None:
        root = st.cfg.data_dir / "work2" / "blobs"
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        prov = st.__dict__["work2_storage"] = LocalStorage(root, st.vault)
    return prov


# ---- workspace file provenance (source vs generated) ----------------------------------------------------------------------
_ORIGIN_LOCK = threading.Lock()


def _origin_file(st, workspace_id: str) -> tuple[Path, str, str]:
    root = st.cfg.data_dir / "work2" / "ws_origins"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    purp = "work2:ws_origins"
    addr = hmac.new(st.vault.key_for(purp), workspace_id.encode("utf-8"), hashlib.sha256).hexdigest()
    return root / f"{addr}.enc", purp, addr


def ws_origins(st, workspace_id: str) -> dict[str, str]:
    """Return {path: 'source' | 'generated'} recorded for `workspace_id`."""
    if not workspace_id or not getattr(st, "cfg", None) or not getattr(st, "vault", None):
        return {}
    with _ORIGIN_LOCK:
        p, purp, addr = _origin_file(st, workspace_id)
        if not p.is_file():
            return {}
        try:
            raw = st.vault.decrypt_bytes(p.read_bytes(), purp, addr)
            data = json.loads(raw.decode("utf-8"))
            return {str(k): str(v) for k, v in data.items() if v in ("source", "generated")} if isinstance(data, dict) else {}
        except Exception:
            return {}


def ws_mark_origin(st, workspace_id: str, path: str, origin: str | None) -> None:
    """Record or remove (`origin=None`) provenance ('source' | 'generated') for a workspace-relative path."""
    if not workspace_id or not path or not getattr(st, "cfg", None) or not getattr(st, "vault", None):
        return
    with _ORIGIN_LOCK:
        p, purp, addr = _origin_file(st, workspace_id)
        cur: dict[str, str] = {}
        if p.is_file():
            try:
                raw = st.vault.decrypt_bytes(p.read_bytes(), purp, addr)
                loaded = json.loads(raw.decode("utf-8"))
                if isinstance(loaded, dict):
                    cur = {str(k): str(v) for k, v in loaded.items() if v in ("source", "generated")}
            except Exception:
                cur = {}
        if origin is None:
            cur.pop(path, None)
        elif origin in ("source", "generated"):
            cur[path] = origin
            if len(cur) > 10000:
                for old_k in list(cur.keys())[:len(cur) - 10000]:
                    cur.pop(old_k, None)
        blob = st.vault.encrypt_bytes(json.dumps(cur, separators=(",", ":")).encode("utf-8"), purp, addr)
        tmp = p.with_name(p.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(blob)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)


def file_origin(origins: dict[str, str], path: str) -> str:
    """Resolve provenance for `path` ('source' for user uploads, 'generated' for agent outputs)."""
    if path in origins:
        return origins[path]
    if path == "uploads" or path.startswith("uploads/"):
        return "source"
    return "generated"
