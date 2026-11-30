"""Work 0.22.9: token shares. A seeded simulation drives runs.child_share and the lead's room through starts, finishes, retries,
nested helpers and refusals, and checks the invariants after EVERY step, under the 0.22.6 limits and the new ones."""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

from semechka.work import journal, runs
from semechka.work.journal import Limits, MIN_SHARE, end_reserve, lead_end_reserve, lead_protect
from semechka.work.runner import steps_kept

ORIGINAL_COMMITMENT = runs.children_commitment

LIMITS = {"old": {"tokens": 2_000_000, "wall_s": 3600, "tool_calls": 300},
          "new": {"tokens": 7_000_000, "wall_s": 7200, "tool_calls": 750}}


@dataclass
class Sim:
    id: str
    parent: str | None
    budget: dict
    used_tokens_in: int = 0
    used_tokens_out: int = 0
    status: str = "queued"
    parent_agent_id: str | None = None
    depth: int = 0
    field_extra: dict = field(default_factory=dict)


class World:
    """Agents of one run, as the share functions see them (a stub session that counts agents)."""

    def __init__(self, cap: int, max_agents: int = 12):
        self.cap, self.max_agents, self.n = cap, max_agents, 0
        self.lead = Sim("lead", None, {"tokens": cap})
        self.agents = [self.lead]
        self.run = SimpleNamespace(id="r", budget={"tokens": cap, "agents": max_agents, "wall_s": 7200}, used_tokens_in=0,
                                   used_tokens_out=0)

    def run_totals(self):
        return sum(a.used_tokens_in + a.used_tokens_out for a in self.agents)

    def children(self, pid):
        return [a for a in self.agents if a.parent_agent_id == pid]


class _Count:
    def __init__(self, n):
        self.n = n

    def scalar_one(self):
        return self.n


class _Session:
    def __init__(self, world):
        self.w = world

    def execute(self, q):
        return _Count(len(self.w.agents))


def _commitment(world):
    def fn(s, run, pid):
        tot = 0
        for c in world.children(pid):
            tot += int(c.budget.get("tokens") or 0) if c.status not in ("succeeded", "failed", "cancelled") else (
                c.used_tokens_in + c.used_tokens_out)
        return tot
    return fn


def _check(world: World, where: str):
    """The invariants, after a step of the simulation."""
    cap = world.cap
    lead_used = world.lead.used_tokens_in + world.lead.used_tokens_out
    top = world.children(world.lead.id)
    committed = sum(int(c.budget["tokens"]) if c.status not in ("succeeded", "failed", "cancelled")
                    else c.used_tokens_in + c.used_tokens_out for c in top)
    assert lead_used + committed <= cap, f"{where}: the lead and the helpers hold more than the run has"
    for a in world.agents:
        if a.parent_agent_id is not None:
            assert a.used_tokens_in + a.used_tokens_out <= a.budget["tokens"], f"{where}: {a.id} used more than its share"


def _run_simulation(kind: str, seed: int, steps: int = 400):
    cap = LIMITS[kind]["tokens"]
    rnd = random.Random(seed)
    w = World(cap)
    lim = Limits()
    orig_commit, orig_session = runs.children_commitment, None
    runs.children_commitment = lambda s, run, pid: _commitment(w)(s, run, pid)
    shares_seen = []
    try:
        for step in range(steps):
            live = [a for a in w.agents if a.parent_agent_id is not None and a.status not in ("succeeded", "failed", "cancelled")]
            op = rnd.random()
            if op < 0.45 and len(w.agents) < w.max_agents:
                parent = w.lead if (rnd.random() < 0.8 or not [a for a in w.agents if a.depth == 1 and a.status == "running"]) \
                    else rnd.choice([a for a in w.agents if a.depth == 1 and a.status == "running"])
                parent_obj = Sim(parent.id, parent.parent_agent_id, parent.budget, parent.used_tokens_in, parent.used_tokens_out,
                                 parent.status, parent.parent_agent_id, parent.depth) if parent is not w.lead else w.lead
                share = runs.child_share(_Session(w), w.run, parent_obj, lim)
                if share is None:
                    _check(w, f"{kind}/{seed}/{step}: refused")
                    continue
                assert share >= MIN_SHARE
                c = Sim(f"a{len(w.agents)}", parent.id, {"tokens": share}, depth=parent.depth + 1, parent_agent_id=parent.id,
                        status="running")
                shares_seen.append(share)
                w.agents.append(c)
            elif op < 0.85 and live:
                c = rnd.choice(live)
                use = rnd.randint(0, c.budget["tokens"])          # a helper uses part of its share, never more
                c.used_tokens_in += use // 2
                c.used_tokens_out += use - use // 2
                c.status = "succeeded"                          # finished: its unused share goes back to the pool
            _check(w, f"{kind}/{seed}/{step}")
    finally:
        runs.children_commitment = orig_commit
    return shares_seen


@pytest.mark.parametrize("kind", ["old", "new"])
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_the_shares_never_add_up_to_more_than_the_run_has(kind, seed):
    shares = _run_simulation(kind, seed)
    assert shares, "some helpers were started"


@pytest.mark.parametrize("kind", ["old", "new"])
def test_helpers_with_equal_needs_get_similar_shares(kind):
    cap = LIMITS[kind]["tokens"]
    w = World(cap)
    runs.children_commitment = lambda s, run, pid: _commitment(w)(s, run, pid)
    try:
        shares = []
        for i in range(11):                                       # the 11 helpers, one after another, all still running
            share = runs.child_share(_Session(w), w.run, w.lead, Limits())
            shares.append(share)
            w.agents.append(Sim(f"h{i}", w.lead.id, {"tokens": share}, depth=1, parent_agent_id=w.lead.id, status="running"))
        assert max(shares) <= 2 * min(shares)
        assert lead_protect(cap, 0) + sum(shares) <= cap
        assert min(shares) >= MIN_SHARE
    finally:
        runs.children_commitment = ORIGINAL_COMMITMENT


@pytest.mark.parametrize("kind", ["old", "new"])
def test_unused_tokens_of_finished_helpers_go_back_and_nothing_is_counted_twice(kind):
    cap = LIMITS[kind]["tokens"]
    w = World(cap)
    runs.children_commitment = lambda s, run, pid: _commitment(w)(s, run, pid)
    try:
        first = runs.child_share(_Session(w), w.run, w.lead, Limits())
        h = Sim("h0", w.lead.id, {"tokens": first}, depth=1, parent_agent_id=w.lead.id, status="running")
        w.agents.append(h)
        before = runs.child_share(_Session(w), w.run, w.lead, Limits())
        h.used_tokens_in, h.status = 1000, "succeeded"            # used 1000 of its share, then finished
        after = runs.child_share(_Session(w), w.run, w.lead, Limits())
        assert after >= before                                    # the unused part is back in the pool
        assert runs.children_commitment(None, w.run, w.lead.id) == 1000   # a finished helper holds only what it used
    finally:
        runs.children_commitment = ORIGINAL_COMMITMENT


def test_the_reserves_and_protection_have_the_agreed_values():
    assert lead_protect(7_000_000, 844_000) == 1_400_000          # 20 % protected; the 844k of one large run fits
    assert lead_protect(7_000_000, 1_500_000) == 1_500_000 + lead_end_reserve(7_000_000)
    assert lead_end_reserve(7_000_000) == 200_000 and lead_end_reserve(2_000_000) == 200_000
    assert end_reserve(400_000) == 100_000 and end_reserve(10_000_000) == 120_000
    assert [steps_kept(n) for n in (40, 80, 12, 2, 1)] == [3, 3, 3, 1, 0]   # a limit of two or more keeps one turn for the answer


class _Rows2:
    def __init__(self, rows):
        self.rows = rows

    def scalars(self):
        return self

    def __iter__(self):
        return iter(self.rows)


class _Sess2:
    def __init__(self, agents):
        self.agents = agents

    def execute(self, q):
        return _Rows2(self.agents)


def test_a_finished_child_counts_its_nested_use_once_at_any_depth():
    # 0.22.9 (A4): helper H used 100k; its two finished helpers used 400k and 600k. Only 1.1M is held, not 100k.
    run = SimpleNamespace(id="r")
    lead = Sim("lead", None, {"tokens": 7_000_000})
    h = Sim("h", "lead", {"tokens": 3_000_000}, used_tokens_out=100_000, parent_agent_id="lead", status="succeeded")
    g1 = Sim("g1", "h", {"tokens": 1_000_000}, used_tokens_in=400_000, parent_agent_id="h", status="succeeded")
    g2 = Sim("g2", "g1", {"tokens": 500_000}, used_tokens_in=600_000, parent_agent_id="g1", status="succeeded")
    assert runs.children_commitment(_Sess2([lead, h, g1, g2]), run, "lead") == 1_100_000
    live = Sim("l", "h", {"tokens": 800_000}, parent_agent_id="h", status="running")
    h.status = "succeeded"
    assert runs.children_commitment(_Sess2([lead, h, g1, g2, live]), run, "lead") == 1_100_000 + 800_000   # live child: full share
