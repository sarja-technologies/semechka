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

# Saving phase (0.22.9): once an agent's budget is used up it gets a few turns that offer only these tools, so finished
# files are saved and the agent can report back. Each agent starts at most SAVE_CALLS saving calls in that phase (finish counts).
SAVE_TOOLS = frozenset({"write_file", "edit_file", "finish"})
SAVE_TURNS = 2          # model turns of the saving phase per agent (persisted in the agent's budget as save_left)
SAVE_CALLS = 3          # tool calls kept back per agent for saving (the agent's share minus this is for normal work)
RUN_TOOL_RESERVE = 36   # tool calls kept back per run for saving phases of its agents (12 agents x SAVE_CALLS)


# ---- tool-call reserves (0.22.9): ONE rule for the closing checks and for every call -----------------------------------------
# A run keeps back run_keep(cap) = min(RUN_TOOL_RESERVE, cap // 20) of its calls for its agents' saving phases (a limit under
# 20 keeps none). An agent keeps back agent_keep(acap) = min(SAVE_CALLS, acap // 4) of its own calls. An ordinary call needs
# room under both: `used < acap - agent_keep` and `run_used < cap - run_keep`.
# A saving call (write_file, edit_file, finish, once the agent is in its saving phase) may use the run's calls down to
# lead_save_keep(cap) = min(SAVE_CALLS, run_keep // 2) left: a helper's saving stops there, so the lead keeps its last calls.
# The lead's own saving calls may use the run's whole limit. No call goes over the agent's limit or the run's limit.
# Each agent starts at most SAVE_CALLS saving calls in its saving phase (its budget counts them, in the same transaction).
# A limit of 1 to 3 keeps nothing back, and closing starts when the run's used calls reach run_closing_at(cap).
# What each size keeps back, from the formulas above (run / agent / lead_save):
#   limit    1-3  4-7  8-11  12-19  20-39  40-59  60-79  80-99  100-119  120-139  140-299  300-719  720+
#   run        0    0     0      0      1      2      3      4        5        6     7-14    15-35    36
#   agent      0    1     2      3      3      3      3      3        3        3        3        3     3
#   lead_save  0    0     0      0      0      1      1      2        2        3        3        3     3
def run_keep(cap: int) -> int:
    return min(RUN_TOOL_RESERVE, int(cap or 0) // 20)


def lead_save_keep(cap: int) -> int:
    """The run's calls a helper's saving call may not use: the lead's last saving calls (at most SAVE_CALLS)."""
    return min(SAVE_CALLS, run_keep(cap) // 2)


def agent_keep(acap: int) -> int:
    return min(SAVE_CALLS, int(acap or 0) // 4)


def run_closing_at(cap: int) -> int:
    return int(cap or 0) - run_keep(cap)


def agent_closing_at(acap: int) -> int:
    return int(acap or 0) - agent_keep(acap)
FINAL_RESERVE_MAX = 160_000   # tokens kept back per run for the last turns (wrap-up or saving) of its agents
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
    tokens: int = 7_000_000              # run budget: prompt + output tokens (0.22.9: was 3 000 000)
    wall_s: int = 7200                   # run budget: wall-clock seconds (0.22.9: was 3600)
    tool_calls: int = 750                # run budget: tool calls (0.22.9: was 300)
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


# ---- the clock and the end of a run's budget (0.22.9) ----------------------------------------------------------------------
_clock = time.time          # tests replace this with a fake clock


def clock() -> float:
    """Wall time for every Work budget, deadline and timestamp (tests replace `_clock`)."""
    return _clock()


def wrap_time_s(wall_s: int) -> int:
    """Seconds kept back for the last turns of a wall budget: an eighth of it, between 5 s and 900 s (the lead's answer stage)."""
    return int(min(900, max(5, int(wall_s) // 8)))


def final_reserve(cap: int) -> int:
    """Tokens kept back from a run's token budget for the last turns of its agents: a fifth of it, at most FINAL_RESERVE_MAX."""
    return int(min(max(0, int(cap)) // 5, FINAL_RESERVE_MAX))


LEAD_SHARE_FRAC = 0.2        # 0.22.9: the lead's protected share of the run's tokens (helpers never get it)
MIN_SHARE = 60_000           # 0.22.9: a helper share below this cannot cover useful work plus its saving turns: no helper starts
NESTED_SLOTS = 3             # 0.22.9: a helper's children are planned for this many at a time (they share its share)


def lead_end_reserve(cap: int) -> int:
    """Tokens the lead keeps back for its saving turns and its answer (0.22.9): a tenth of the run, at most 200 000, and at
    least 6 000 (or half a small run) so that a wrap-up prompt of a few thousand tokens still gets its answer turn."""
    c = max(0, int(cap))
    return int(max(min(c // 10, 200_000), min(c // 2, 6_000)))


def end_reserve(share: int) -> int:
    """Tokens a helper keeps back from its own share for its saving turns (0.22.9): a quarter, at most 120 000."""
    return int(min(max(0, int(share)) // 4, 120_000))


def lead_protect(cap: int, lead_used: int) -> int:
    """Tokens the lead is guaranteed (0.22.9): a fifth of the run, or what it used plus what it still needs to end, if more."""
    return int(max(int(cap * LEAD_SHARE_FRAC), int(lead_used) + lead_end_reserve(cap)))


def _budget(run) -> dict:
    return dict(run.budget or {})


def run_clock(run, t: float | None = None) -> float:
    """Seconds of the run's own time so far. Time while the whole run is paused by the person does not count (0.22.9).
    Runs from before 0.22.9 have no paused values, so they count all their time as before."""
    t = clock() if t is None else t
    if not run.started_at:
        return 0.0
    b = run.budget or {}
    paused = float(b.get("paused_s") or 0.0)
    if b.get("paused_at"):
        paused += max(0.0, t - float(b["paused_at"]))
    return max(0.0, t - float(run.started_at) - paused)


ANSWER_EST_S = 30        # 0.22.9 (B6): the lead's answer stage is at least this long when the run has the time (no measured speed yet)
MIN_STAGE_S = 5          # 0.22.9 (B5): the shortest finishing stage worth giving a depth; fewer nested depths are allowed instead


def finish_plan(run) -> dict | None:
    """The run's finishing schedule in run seconds (0.22.9, revised). The last W seconds are the lead's answer stage; before it,
    one stage of G seconds per helper depth, deepest first. W plus all stages never take more than a third of the wall budget
    (for every limit and depth). When there is no room for a stage of MIN_STAGE_S per depth, fewer depths are used (D), so
    helpers at the unused depths cannot start. answer_model is False when the answer window is too short for a model turn: the
    lead then gets the last-resort text. When the run started closing (tokens or tool calls ran short) the block starts then."""
    b = run.budget or {}
    wall = int(b.get("wall_s") or 0)
    if not wall or not run.started_at:
        return None
    budget = wall // 3
    W = min(max(wrap_time_s(wall), ANSWER_EST_S), budget)
    rem = budget - W
    configured = max(1, int(b.get("depth") or Limits().max_depth))
    D = min(configured, rem // MIN_STAGE_S) if rem >= MIN_STAGE_S else 0
    G = rem // D if D else 0
    F = W + D * G
    start = float(wall - F)
    if b.get("closing_at") is not None:
        start = min(start, float(b["closing_at"]))
    start = max(0.0, start)
    return {"wall": wall, "W": W, "G": G, "D": D, "F": F, "block_start": start, "block_end": min(float(wall), start + F),
            "answer_model": W >= ANSWER_EST_S}


def stage(run, depth: int) -> tuple[float, float] | None:
    """(start, end) in run seconds of the finishing stage of an agent at `depth` (0 = the lead). None without a wall budget."""
    p = finish_plan(run)
    if p is None:
        return None
    if depth <= 0:
        return (p["block_start"] + p["D"] * p["G"], p["block_end"])
    d = min(int(depth), p["D"])
    s0 = p["block_start"] + (p["D"] - d) * p["G"]
    return (s0, s0 + p["G"])


def at_run_second(run, sec: float, t: float | None = None) -> float:
    """The clock time at which the run reaches `sec` run seconds, if its clock runs now (a paused run uses the time it resumes)."""
    t = clock() if t is None else t
    return t + (float(sec) - run_clock(run, t))


def closing(run) -> bool:
    """True once the run has started closing: its time block has begun, or a token or tool-call limit started it (0.22.9).
    Closing never reopens."""
    if (run.budget or {}).get("closing_at") is not None:
        return True
    p = finish_plan(run)
    return p is not None and run_clock(run) >= p["block_start"]


def run_closing(run, now: float | None = None) -> bool:
    """True once a run can start no new helper: closing has begun (see closing)."""
    return closing(run)


def run_deadline(run) -> float | None:
    """The clock time at which the lead's answer stage starts (the lead's own deadline for waits); None without a wall budget."""
    s = stage(run, 0)
    return None if s is None else at_run_second(run, s[0])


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
