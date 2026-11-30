"""Plumbing shared by the Work orchestrator (workstream "engine"): state sets, encryption, fenced writes, atomic budget
counters, limits from settings and the dedicated thread pools.

Rules the rest of the engine relies on (investigation 04, sections 3.4, 3.8, 3.13):
  * every write is one short transaction with no network IO inside (`write`), retried when the database is locked;
  * a runner's writes are FENCED by the agent's `lease_epoch`: `owned()` checks it inside the write transaction, which under
    SQLite's BEGIN IMMEDIATE plus the process-wide write gate cannot interleave with another writer; a mismatch raises
    `LeaseLost` and the stale runner stops without writing;
  * budgets are column counters changed by one conditional UPDATE, so N concurrent agents can never jointly overshoot;
  * orchestrator work never uses the event loop's default executor (`asyncio.to_thread`): journal writes, the heartbeat and
    tool bodies have their own pools, so a busy tool cannot starve HTTP/SSE or cause a false lease expiry.
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import re
import logging
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, fields
from typing import Any, Callable, TypeVar

from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError

from .models import WkAgent, WkRun

log = logging.getLogger("semechka.work")
T = TypeVar("T")

RUN_TERMINAL = frozenset({"succeeded", "partial_success", "failed", "cancelled"})
AGENT_TERMINAL = frozenset({"succeeded", "failed", "cancelled"})
AGENT_WAITING = frozenset({"waiting_approval", "waiting_children", "waiting_input"})
AGENT_LIVE = frozenset({"running", "cancelling"})          # statuses that hold a lease
TASK_TERMINAL = frozenset({"succeeded", "failed", "blocked", "skipped", "cancelled"})
CALL_TERMINAL = frozenset({"succeeded", "failed", "denied", "cancelled"})

LEASE_S = 90.0
HEARTBEAT_S = 15.0
LEAD_KEY = "__lead__"


class LeaseLost(Exception):
    """The agent row is no longer ours (reclaimed after a restart or by the reaper). The runner stops without writing."""


# ---- encryption (org content purpose, the same as work_svc.enc so key rotation and retention tooling apply) --------------
def enc(st, org_id: str, text: str | None) -> str:
    return st.vault.encrypt(text, f"org:{org_id}:content") if text else ""


def dec(st, org_id: str, blob: str | None) -> str:
    return st.vault.decrypt(blob, f"org:{org_id}:content") if blob else ""


def enc_json(st, org_id: str, obj: Any) -> str:
    return enc(st, org_id, json.dumps(obj, separators=(",", ":"), default=str))


def dec_json(st, org_id: str, blob: str | None, default: Any = None) -> Any:
    raw = dec(st, org_id, blob)
    if not raw:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


# ---- thread pools --------------------------------------------------------------------------------------------------------
POOL_SIZES = {"db": 4, "hb": 1, "tool": 8}
_pools: dict[str, ThreadPoolExecutor] = {}
_pools_lock = threading.Lock()


def pool(name: str) -> ThreadPoolExecutor:
    with _pools_lock:
        p = _pools.get(name)
        if p is None:
            p = _pools[name] = ThreadPoolExecutor(max_workers=POOL_SIZES[name], thread_name_prefix=f"wk-{name}")
        return p


async def run_in(name: str, fn: Callable[..., T], *a, **kw) -> T:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(pool(name), functools.partial(fn, *a, **kw))


async def in_db(fn: Callable[..., T], *a, **kw) -> T:
    return await run_in("db", fn, *a, **kw)


# ---- transactions --------------------------------------------------------------------------------------------------------
def write(st, fn: Callable[[Any], T]) -> T:
    """Run fn(session) in one write transaction. A locked database is retried 3 times (0.2 / 0.5 / 1 s), like jobs_svc.run_job;
    fn may run more than once, so it must only change the database."""
    delays = (0.2, 0.5, 1.0)
    for i in range(len(delays) + 1):
        try:
            with st.db.session(write=True) as s:
                return fn(s)
        except OperationalError as e:
            if "locked" not in str(e).lower() or i == len(delays):
                raise
            time.sleep(delays[i])
    raise AssertionError("unreachable")


def in_write_tx(s) -> bool:
    """True while `s` holds the database write lock (a writer session: BEGIN IMMEDIATE behind the process-wide write gate).
    Code that would call the network checks this and uses cached data instead: nothing may wait on the network or a model
    while every other writer of the process waits for it."""
    try:
        if not s.in_transaction():
            return False
        return bool(s.connection().get_execution_options().get("immediate"))
    except Exception:  # noqa: BLE001 - a closed / unusual session: not ours to judge
        return False


def read(st, fn: Callable[[Any], T]) -> T:
    with st.db.session() as s:
        return fn(s)


def owned(s, agent_id: str, epoch: int) -> WkAgent:
    """The agent row, if this runner still holds its lease (checked inside the write transaction)."""
    a = s.execute(select(WkAgent).where(WkAgent.id == agent_id).with_for_update()).scalar_one_or_none()
    if a is None or a.lease_epoch != epoch or a.status not in AGENT_LIVE:
        raise LeaseLost(agent_id)
    return a


def fenced_update(s, agent_id: str, epoch: int, **values) -> None:
    """UPDATE wk_agents ... WHERE id AND lease_epoch: the fencing primitive (rowcount 0 = somebody else owns the agent)."""
    n = s.execute(update(WkAgent).where(WkAgent.id == agent_id, WkAgent.lease_epoch == epoch).values(**values)
                  .execution_options(synchronize_session=False)).rowcount
    if n != 1:
        raise LeaseLost(agent_id)


# ---- atomic budget counters ----------------------------------------------------------------------------------------------
def reserve_tokens(s, run_id: str, n: int, cap: int) -> bool:
    """Reserve n output tokens against the run's token cap before a model call (true-up with settle_tokens after)."""
    r = s.execute(update(WkRun).where(WkRun.id == run_id, WkRun.used_tokens_in + WkRun.used_tokens_out + n <= cap)
                  .values(used_tokens_out=WkRun.used_tokens_out + n).execution_options(synchronize_session=False))
    return r.rowcount == 1


def settle_tokens(s, run_id: str, reserved: int, tokens_in: int, tokens_out: int) -> None:
    s.execute(update(WkRun).where(WkRun.id == run_id)
              .values(used_tokens_out=WkRun.used_tokens_out - reserved + tokens_out, used_tokens_in=WkRun.used_tokens_in + tokens_in)
              .execution_options(synchronize_session=False))


def take(s, run_id: str, column: str, cap: int, n: int = 1) -> bool:
    """used_<column> += n if that stays within cap (tool_calls, agents)."""
    col = getattr(WkRun, f"used_{column}")
    r = s.execute(update(WkRun).where(WkRun.id == run_id, col + n <= cap).values({col: col + n})
                  .execution_options(synchronize_session=False))
    return r.rowcount == 1


# ---- limits (settings work2.*, sub-block "work2:engine" in settings_reg.py) -----------------------------------------------
@dataclass
class Limits:
    max_running_agents: int = 6          # whole server
    per_user: int = 4                    # running agents of one person
    max_parallel_agents: int = 3         # default per run
    parallel_ceiling: int = 8            # most a run may ask for
    max_depth: int = 2                   # delegation depth (lead = 0)
    max_agents: int = 12                 # agents per run, lead included
    max_parallel_tools: int = 4          # tool calls of one run at once
    tokens: int = 2_000_000              # run budget: prompt + output tokens
    wall_s: int = 3600                   # run budget: wall-clock seconds
    tool_calls: int = 300                # run budget: tool calls
    agent_steps: int = 40                # model turns per agent
    approval_timeout_s: int = 3600       # an unanswered approval is denied after this
    max_tokens_per_call: int = 4096
    exec_mem_mb: int = 2048
    exec_cpus: float = 2.0
    exec_ttl_s: int = 3600
    exec_timeout_s: int = 900
    output_chars: int = 12000            # longest tool output shown to a model
    artifact_max_mb: int = 64
    upload_max_mb: int = 100


SETTING_KEYS = {
    "max_running_agents": "work2.max_running_agents", "per_user": "work2.max_running_agents_per_user",
    "max_parallel_agents": "work2.max_parallel_agents", "parallel_ceiling": "work2.max_parallel_agents_ceiling",
    "max_depth": "work2.max_depth", "max_agents": "work2.max_agents", "max_parallel_tools": "work2.max_parallel_tools",
    "tokens": "work2.budget_tokens", "wall_s": "work2.budget_wall_s", "tool_calls": "work2.budget_tool_calls",
    "agent_steps": "work2.agent_max_steps", "approval_timeout_s": "work2.approval_timeout_s",
    "max_tokens_per_call": "work2.max_tokens_per_call", "exec_mem_mb": "work2.exec_mem_mb", "exec_cpus": "work2.exec_cpus",
    "exec_ttl_s": "work2.exec_ttl_s", "exec_timeout_s": "work2.exec_timeout_s", "output_chars": "work2.tool_output_chars",
    "artifact_max_mb": "work2.artifact_max_mb", "upload_max_mb": "work2.upload_max_mb",
}


def limits(st, s) -> Limits:
    out = Limits()
    for f in fields(Limits):
        try:
            v = st.settings.deployment(s, SETTING_KEYS[f.name])
        except KeyError:  # registry without the key (an older settings_reg): keep the built-in default
            continue
        if v is not None:
            setattr(out, f.name, type(getattr(out, f.name))(v))
    out.max_parallel_agents = max(1, min(out.max_parallel_agents, out.parallel_ceiling))
    return out


# ---- small helpers -------------------------------------------------------------------------------------------------------
def args_hash(tool: str, args: Any) -> str:
    return hashlib.sha1(f"{tool}:{json.dumps(args, sort_keys=True, default=str)}".encode()).hexdigest()[:40]


def idem_key(agent_id: str, step_n: int, idx: int) -> str:
    """Deterministic per tool call (the same trick as work_tools.job_key): a restarted call re-attaches, never starts twice."""
    return "wk" + hashlib.sha1(f"{agent_id}:{step_n}:{idx}".encode()).hexdigest()[:30]


def est_tokens(text: str) -> int:
    """Conservative estimate (about 3 characters per token for mixed text and code)."""
    return len(text) // 3 + 1


def clip(text: str, n: int) -> str:
    text = text or ""
    if len(text) <= n:
        return text
    head = max(0, n - 120)
    return text[:head] + f"\n[... {len(text) - head} characters cut ...]"


def backoff(attempt: int) -> float:
    return min(300.0, 5.0 * 2 ** attempt) * random.uniform(0.8, 1.2)


def first_line(text: str, n: int = 120) -> str:
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    return line[:n]


# ---- what an agent is called -------------------------------------------------------------------------------------------------
_NUM = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)"
_ROLE = r"(?:research\s+(?:agent|helper)|research(?:er)?|sub-?agent|agent|helper|worker)"
_SEP = r"\s*[:\u2013\u2014|-]\s+"
# "Wave 1", "Batch 2" (never part of a topic); "Phase 3", "Part 2"... only as a label, with a separator or nothing after it
_SERIES = re.compile(rf"^\(?(?:(?:wave|batch)\s*#?{_NUM}\b\)?(?:{_SEP}|[\s,.]+|$)|"
                     rf"(?:phase|round|step|stage|part|group|team|track)\s*#?{_NUM}\b\)?(?:{_SEP}|\s*$|\s+(?={_ROLE}\b)))", re.I)
_LABEL = re.compile(rf"^(?:(?:research\s+)?(?:researcher|sub-?agent|agent|helper|worker)\s*(?:#?{_NUM}\b|[A-H]\b)?|"
                    rf"research\s+(?:#?{_NUM}|[A-H]))(?:{_SEP}|\s*$)", re.I)
_AFTER_SERIES = re.compile(rf"^{_ROLE}\b\s*(?:#?{_NUM}\b|[A-H]\b(?=\s*[:\u2013\u2014-]))?\s*[:\u2013\u2014-]?\s*(?:(?:on|for|into|about)\s+)?", re.I)
_SUFFIX = re.compile(r"(?<!\ba)(?<!\ban)(?<!\bthe)(?<!\bfor)(?<!\bof)(?<!\bas)\s+(?:research\s+(?:agent|helper)|researcher|sub-?agent)\s*$", re.I)
_OPENING = re.compile(r"^(?:you are [^.\n]*\.\s*)?(?:(?:your (?:task|job|goal) is to|task:|goal:|objective:|please)\s+)?"
                      r"(?:(?:research|investigate|find out)\s+)?", re.I)


def agent_title(title: str, brief: str = "") -> str:
    """The name a person sees for an agent: what it works on. Labels that only number or type it ("Wave 1 research A:",
    "Researcher 2 -") are dropped; when nothing is left, the name is the start of its brief."""
    raw = " ".join((title or "").split())
    name, cut = raw, _SERIES.sub("", raw, count=1)
    if cut != raw:
        name = _AFTER_SERIES.sub("", cut, count=1)
    name = _SUFFIX.sub("", _LABEL.sub("", name, count=1)).strip(" :-\u2013\u2014|")
    if not name:
        text = " ".join(_OPENING.sub("", first_line(brief, 400).strip(), count=1).split())
        name = re.split(r"(?<=[.!?;:])\s", text, maxsplit=1)[0].rstrip(".!?;:")
        if len(name) > 60:
            name = name[:60].rsplit(" ", 1)[0] + "\u2026"
    if not name:
        return raw
    word = name.split(" ", 1)[0]
    return name[0].upper() + name[1:] if word.islower() else name
