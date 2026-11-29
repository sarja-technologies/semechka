"""Request authentication: source allowlist, then HMAC-SHA256 request signatures (API.md section 1).

Implemented as a pure ASGI middleware so EVERY route is covered before routing, including ones that would 404, and the
body is hashed exactly as received. The key never leaves this module; logs carry the key id only.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
import threading
import time
from pathlib import Path

NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
UNSIGNED = {"/health", "/v1/health"}


class AuthError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def key_id(key: bytes) -> str:
    return "k-" + hashlib.sha256(key).hexdigest()[:12]


def read_key_file(path: str) -> bytes:
    """A key file holds hex. Refuse files other people can read: a readable key is a leaked key."""
    st = os.stat(path)
    if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077:
        raise ValueError(f"key file {path} must be a regular file with mode 0600")
    raw = Path(path).read_text().strip()
    key = bytes.fromhex(raw)
    if len(key) < 32:
        raise ValueError(f"key file {path} holds fewer than 32 bytes")
    return key


def load_keys(files: list[str]) -> dict[str, bytes]:
    """Every listed key file that exists is accepted (an optional probe key may be absent); at least one must load."""
    keys: dict[str, bytes] = {}
    for f in files:
        if not os.path.exists(f):
            continue
        k = read_key_file(f)
        keys[key_id(k)] = k
    if not keys:
        raise ValueError("no signing key file could be loaded")
    return keys


def canonical(method: str, path: str, query: str, ts: str, nonce: str, body: bytes) -> bytes:
    return "\n".join([method.upper(), path, query, ts, nonce, hashlib.sha256(body).hexdigest()]).encode()


def sign(key: bytes, method: str, path: str, query: str, ts: str, nonce: str, body: bytes) -> str:
    return hmac.new(key, canonical(method, path, query, ts, nonce, body), hashlib.sha256).hexdigest()


class NonceCache:
    """Nonces seen within the replay window. Bounded: when full, the oldest entries are dropped after expiry pruning."""

    def __init__(self, ttl_s: float, max_entries: int = 200_000):
        self.ttl, self.max = ttl_s, max_entries
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def check_and_add(self, nonce: str, now: float) -> bool:
        """True if the nonce is new (and records it), False if it is a replay."""
        with self._lock:
            if len(self._seen) >= self.max:
                self._prune(now)
                while len(self._seen) >= self.max:          # still full: drop oldest (dicts keep insertion order)
                    self._seen.pop(next(iter(self._seen)))
            exp = self._seen.get(nonce)
            if exp is not None and exp > now:
                return False
            self._seen[nonce] = now + self.ttl
            return True

    def _prune(self, now: float) -> None:
        for n in [n for n, e in self._seen.items() if e <= now]:
            del self._seen[n]


class Verifier:
    def __init__(self, keys: dict[str, bytes], skew_s: int = 120, started_at: float | None = None):
        self.keys = keys
        self.skew = skew_s
        # A request signed before this process started may be a replay the (in-memory) nonce cache cannot know about.
        self.started_at = (started_at if started_at is not None else time.time()) - 5
        self.nonces = NonceCache(2 * skew_s)

    def verify(self, method: str, path: str, query: str, headers: dict[str, str], body: bytes,
               now: float | None = None) -> str:
        now = time.time() if now is None else now
        kid, ts, nonce, sig = (headers.get(h, "") for h in ("x-wh-key", "x-wh-ts", "x-wh-nonce", "x-wh-sig"))
        if not (kid and ts and nonce and sig):
            raise AuthError(401, "unauthorized", "This request is not signed.")
        key = self.keys.get(kid)
        if key is None:
            raise AuthError(401, "unknown_key", "The signing key is not known to this execution host.")
        if not ts.isdigit() or len(ts) > 12 or not NONCE_RE.match(nonce) or not re.fullmatch(r"[0-9a-f]{64}", sig):
            raise AuthError(401, "unauthorized", "The request signature headers are malformed.")
        t = int(ts)
        if abs(now - t) > self.skew or t < self.started_at:
            raise AuthError(401, "stale_request", "The request timestamp is outside the allowed window (check the clocks).")
        expected = sign(key, method, path, query, ts, nonce, body)
        if not hmac.compare_digest(expected, sig):
            raise AuthError(401, "bad_signature", "The request signature is wrong.")
        if not self.nonces.check_and_add(nonce, now):     # only after the signature: strangers cannot fill the cache
            raise AuthError(401, "replayed_request", "This request was already received.")
        return kid


def _client_ip(scope) -> str:
    c = scope.get("client")
    return c[0] if c else ""


class AuthMiddleware:
    """ASGI middleware: allowlist -> body (bounded) -> signature -> app (body replayed)."""

    def __init__(self, app, verifier: Verifier, allowed_clients: list[str], body_max: int, log=None):
        self.app, self.verifier, self.allowed, self.body_max, self.log = app, verifier, set(allowed_clients), body_max, log

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        ip = _client_ip(scope)
        if self.allowed and ip not in self.allowed:
            return await _reject(send, 403, "forbidden_client", "This address may not use the execution host.")
        path = scope.get("path", "")
        if path in UNSIGNED and scope.get("method") == "GET":
            return await self.app(scope, receive, send)
        body = bytearray()
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            body += msg.get("body", b"")
            if len(body) > self.body_max:
                return await _reject(send, 413, "too_large", "The request body is too large.")
            if not msg.get("more_body"):
                break
        raw_path = scope.get("raw_path") or path.encode()
        raw_path = raw_path.decode("latin-1").split("?", 1)[0]
        query = (scope.get("query_string") or b"").decode("latin-1")
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        try:
            kid = self.verifier.verify(scope["method"], raw_path, query, headers, bytes(body))
        except AuthError as e:
            if self.log:
                self.log("auth_rejected", code=e.code, method=scope.get("method"), path=path, client=ip)
            return await _reject(send, e.status, e.code, e.message)
        scope = dict(scope)
        scope.setdefault("state", {})
        scope["state"]["key_id"] = kid
        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()
        return await self.app(scope, replay, send)


async def _reject(send, status: int, code: str, message: str) -> None:
    body = json.dumps({"detail": {"code": code, "message": message}}).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})
