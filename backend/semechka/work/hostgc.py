"""Deferred clean-up on the execution host (Semechka Work 0.22.0).

When a person, an organisation, a profile or a project is removed, its rows go in the database transaction and its
workspaces on the execution host (files under /work, open sessions) are queued here, then deleted after the commit. The
queue is a small JSON file in the data directory so nothing is forgotten when the host is down or Semechka restarts: the
supervisor drains it at start-up and then at most every DRAIN_EVERY_S while it is not empty.

Only workspace ids are stored (opaque ids such as ws_..., no names or content).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from pathlib import Path

log = logging.getLogger("semechka.work")

DRAIN_EVERY_S = 600
GIVE_UP_AFTER = 200            # attempts (~33 h at the drain interval) before an entry is dropped with a warning
_lock = threading.Lock()
_draining = threading.Lock()


def _path(st) -> Path:
    return Path(st.cfg.data_dir) / "work2" / "host-gc.json"


def _load(st) -> dict:
    p = _path(st)
    try:
        d = json.loads(p.read_text())
        return d if isinstance(d, dict) and isinstance(d.get("workspaces"), dict) else {"workspaces": {}}
    except FileNotFoundError:
        return {"workspaces": {}}
    except Exception:
        log.warning("work2: host clean-up queue unreadable; starting a new one", exc_info=True)
        return {"workspaces": {}}


def _save(st, d: dict) -> None:
    p = _path(st)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(d, f)
    os.replace(tmp, p)


def enqueue(st, *, workspaces: list[str]) -> int:
    ws = [w for w in dict.fromkeys(workspaces or []) if isinstance(w, str) and w]
    if not ws:
        return 0
    with _lock:
        d = _load(st)
        for w in ws:
            d["workspaces"].setdefault(w, {"queued_at": time.time(), "attempts": 0, "last_error": ""})
        _save(st, d)
        return len(d["workspaces"])


def pending(st) -> list[str]:
    with _lock:
        return sorted(_load(st)["workspaces"])


async def drain(st) -> dict:
    """Delete every queued workspace on the host (force: open sessions are closed by the host). Entries the host does not
    know any more count as done. Returns {"deleted", "left", "skipped"}."""
    if not _draining.acquire(blocking=False):
        return {"deleted": 0, "left": len(pending(st)), "skipped": "already draining"}
    try:
        todo = pending(st)
        if not todo:
            return {"deleted": 0, "left": 0}
        from . import deps2
        from .journal import in_db, read
        from .contracts import ExecUnavailable
        try:
            be = await in_db(read, st, lambda s: deps2.exec_backend(st, s))
        except ExecUnavailable as e:
            return {"deleted": 0, "left": len(todo), "skipped": str(e)}
        fn = getattr(be, "delete_workspace", None) if be is not None else None
        if fn is None:
            return {"deleted": 0, "left": len(todo), "skipped": "this execution backend keeps no workspaces"}
        done, errors = [], {}
        for w in todo:
            try:
                await fn(w, force=True)
                done.append(w)
            except ExecUnavailable as e:
                if getattr(e, "code", "") == "not_found" or getattr(e, "status", 0) == 404:
                    done.append(w)
                else:
                    errors[w] = str(e)[:300]
            except Exception as e:  # network trouble: keep it for the next drain
                errors[w] = f"{type(e).__name__}: {e}"[:300]
        with _lock:
            d = _load(st)
            for w in done:
                d["workspaces"].pop(w, None)
            for w, err in errors.items():
                e = d["workspaces"].get(w)
                if e is None:
                    continue
                e["attempts"] = int(e.get("attempts", 0)) + 1
                e["last_error"] = err
                if e["attempts"] >= GIVE_UP_AFTER:
                    log.warning("work2: giving up deleting host workspace %s after %d attempts: %s", w, e["attempts"], err)
                    d["workspaces"].pop(w, None)
            _save(st, d)
            left = len(d["workspaces"])
        if done:
            log.info("work2: deleted %d host workspace(s) of removed Work data; %d left", len(done), left)
        return {"deleted": len(done), "left": left}
    finally:
        _draining.release()


def schedule_drain(st) -> bool:
    """Ask the supervisor's loop to drain now (safe from any thread). False when no supervisor runs here; the queue then
    waits for the next start-up or periodic drain."""
    from . import engine
    sup = engine.get(st)
    loop = getattr(sup, "loop", None) if sup is not None else None
    if loop is None or loop.is_closed():
        return False
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is loop:
        sup.background(drain(st))
    else:
        asyncio.run_coroutine_threadsafe(drain(st), loop)
    return True


_last: dict[int, float] = {}


def maybe_drain(sup) -> None:
    """Called from the supervisor's reap tick: drain at most every DRAIN_EVERY_S, and only when something is queued."""
    now = time.monotonic()
    key = id(sup.st)
    if now - _last.get(key, 0.0) < DRAIN_EVERY_S:
        return
    _last[key] = now
    try:
        if not pending(sup.st):
            return
    except Exception:
        return
    sup.background(drain(sup.st))
