"""Durable service state (SQLite on the data disk): workspaces, sessions, execs.

The container runtime and the exec directories are the ground truth for liveness; this database is what lets the
service answer for things it started before a restart (idempotency keys, ownership, deadlines).
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS workspaces (
  id TEXT PRIMARY KEY, instance TEXT NOT NULL, quota_mb INTEGER NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY, workspace TEXT NOT NULL, instance TEXT NOT NULL, template TEXT NOT NULL, network TEXT NOT NULL,
  mem_mb INTEGER NOT NULL, cpus REAL NOT NULL, pids INTEGER NOT NULL, ttl_s INTEGER NOT NULL, deadline REAL NOT NULL,
  labels TEXT NOT NULL, container TEXT NOT NULL, cgroup TEXT NOT NULL DEFAULT '', state TEXT NOT NULL,
  created_at REAL NOT NULL, last_used_at REAL NOT NULL, ended_at REAL, end_reason TEXT);
CREATE INDEX IF NOT EXISTS ix_sessions_state ON sessions(state);
CREATE TABLE IF NOT EXISTS execs (
  id TEXT PRIMARY KEY, session TEXT NOT NULL, idem_key TEXT, cmd_hash TEXT NOT NULL, timeout_s INTEGER NOT NULL,
  state TEXT NOT NULL, exit_code INTEGER, started REAL NOT NULL, ended REAL, UNIQUE(session, idem_key));
CREATE INDEX IF NOT EXISTS ix_execs_state ON execs(state);
"""


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.executescript(SCHEMA)

    def _q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def _x(self, sql: str, args: tuple = ()) -> int:
        with self._lock:
            return self._db.execute(sql, args).rowcount

    # ---- workspaces ----
    def workspace(self, ws: str) -> dict | None:
        r = self._q("SELECT * FROM workspaces WHERE id=?", (ws,))
        return dict(r[0]) if r else None

    def put_workspace(self, ws: str, instance: str, quota_mb: int) -> bool:
        """Insert or update the quota. Returns True when it was created."""
        with self._lock:
            cur = self._db.execute("INSERT OR IGNORE INTO workspaces(id, instance, quota_mb, created_at) VALUES (?,?,?,?)",
                                   (ws, instance, quota_mb, time.time()))
            if cur.rowcount:
                return True
            self._db.execute("UPDATE workspaces SET quota_mb=? WHERE id=?", (quota_mb, ws))
            return False

    def delete_workspace(self, ws: str) -> None:
        self._x("DELETE FROM workspaces WHERE id=?", (ws,))

    def workspaces(self) -> list[dict]:
        return [dict(r) for r in self._q("SELECT * FROM workspaces")]

    # ---- sessions ----
    @staticmethod
    def _sess(r: sqlite3.Row) -> dict:
        d = dict(r)
        d["labels"] = json.loads(d["labels"])
        return d

    def add_session(self, s: dict) -> None:
        cols = ["id", "workspace", "instance", "template", "network", "mem_mb", "cpus", "pids", "ttl_s", "deadline", "labels",
                "container", "cgroup", "state", "created_at", "last_used_at"]
        vals = [json.dumps(s[c]) if c == "labels" else s[c] for c in cols]
        self._x(f"INSERT INTO sessions({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", tuple(vals))

    def session(self, sid: str) -> dict | None:
        r = self._q("SELECT * FROM sessions WHERE id=?", (sid,))
        return self._sess(r[0]) if r else None

    def sessions(self, *, state: str | None = None, workspace: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM sessions WHERE 1=1", []
        if state:
            sql += " AND state=?"
            args.append(state)
        if workspace:
            sql += " AND workspace=?"
            args.append(workspace)
        return [self._sess(r) for r in self._q(sql + " ORDER BY created_at", tuple(args))]

    def touch_session(self, sid: str) -> None:
        self._x("UPDATE sessions SET last_used_at=? WHERE id=?", (time.time(), sid))

    def set_session_cgroup(self, sid: str, cgroup: str) -> None:
        self._x("UPDATE sessions SET cgroup=? WHERE id=?", (cgroup, sid))

    def end_session(self, sid: str, state: str, reason: str) -> bool:
        """Running -> ended. Returns False if it had already ended (keeps the first reason)."""
        return self._x("UPDATE sessions SET state=?, end_reason=?, ended_at=? WHERE id=? AND state='running'",
                       (state, reason, time.time(), sid)) > 0

    def purge_sessions(self, older_than: float) -> list[str]:
        rows = self._q("SELECT id FROM sessions WHERE state!='running' AND ended_at < ?", (older_than,))
        ids = [r["id"] for r in rows]
        for i in ids:
            self._x("DELETE FROM sessions WHERE id=?", (i,))
        return ids

    # ---- execs ----
    def add_exec(self, x: dict) -> None:
        self._x("INSERT INTO execs(id, session, idem_key, cmd_hash, timeout_s, state, started) VALUES (?,?,?,?,?,?,?)",
                (x["id"], x["session"], x["idem_key"], x["cmd_hash"], x["timeout_s"], "running", x["started"]))

    def exec(self, xid: str) -> dict | None:
        r = self._q("SELECT * FROM execs WHERE id=?", (xid,))
        return dict(r[0]) if r else None

    def exec_by_key(self, sid: str, key: str) -> dict | None:
        r = self._q("SELECT * FROM execs WHERE session=? AND idem_key=?", (sid, key))
        return dict(r[0]) if r else None

    def execs(self, *, state: str | None = None, session: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM execs WHERE 1=1", []
        if state:
            sql += " AND state=?"
            args.append(state)
        if session:
            sql += " AND session=?"
            args.append(session)
        return [dict(r) for r in self._q(sql, tuple(args))]

    def finish_exec(self, xid: str, state: str, exit_code: int | None, ended: float | None) -> None:
        self._x("UPDATE execs SET state=?, exit_code=?, ended=? WHERE id=? AND state='running'", (state, exit_code, ended, xid))

    def delete_exec(self, xid: str) -> None:
        self._x("DELETE FROM execs WHERE id=?", (xid,))

    def close(self) -> None:
        with self._lock:
            self._db.close()
