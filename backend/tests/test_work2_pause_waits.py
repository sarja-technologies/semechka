"""Work 0.22.9, review round 2 (A6, B7): waits do not expire while a run is paused or being paused; resume extends each wait once;
runs paused before 0.22.9 (no pause marks) resume with a fallback. Real supervisor for A6; pure calls for B7."""
from __future__ import annotations

import time
from types import SimpleNamespace

from sqlalchemy import select

from semechka.work import runs
from semechka.work.models import WkAgent, WkRun

from .test_work2_stages import LIMITS, _agent, _run, clk  # noqa: F401  (clk is a fixture)
from .work2_fakes import call, last_user, say, wait_until, w2  # noqa: F401  (w2 is a fixture)


class _Rows:
    def __init__(self, agents):
        self.agents = agents

    def execute(self, _q):
        return SimpleNamespace(scalars=lambda: iter(self.agents))


def test_a_wait_does_not_expire_while_the_run_is_paused(w2, clk):  # noqa: F811
    # 7 200 s wall: the finishing block starts at 4 800 s, so a 200 s pause here cannot close the run (that would end the helper)
    cid = w2.conversation(mode="full", limits={"wall_s": 7200})

    def lead(turn, m, tools):
        if turn == 0:
            return call("spawn_agent", title="Dig", brief="[[helper]] keep digging", role="research", key="helper")
        if turn == 1:
            return call("wait_for", timeout_s=50)
        return say("answer after the wait")

    def helper(turn, m, tools):
        return Reply(calls=[("list_files", {})], delay=0.3)   # keeps working (paced): the lead's wait is the only thing that can end
    w2.model.script("lead", lead)
    w2.model.script("helper", helper)
    rid = w2.send(cid, "[[lead]] dig")["run_id"]
    wait_until(lambda: (_agent(w2, rid, lead=True) or [None])[0] is not None and
               (_agent(w2, rid, lead=True)[0].status == "waiting_children"), 30, what="the lead waiting for its helper")
    until0 = float(_agent(w2, rid, lead=True)[0].waiting_on["until"])

    def tx(fn):                                                 # the write session: the engine writes at the same time
        with w2.st.db.session(write=True) as s:
            return fn(s)
    tx(lambda s: runs.request_pause(w2.st, s, s.get(WkRun, rid), "test"))
    clk.t += 200.0                                              # well past the wait's deadline, while paused or pausing
    time.sleep(2)
    lead_row = _agent(w2, rid, lead=True)[0]
    assert (lead_row.waiting_on or {}).get("tasks"), f"the wait ended during the pause (status {lead_row.status})"
    assert not any("answer after the wait" in str(m) for m in [last_user(e["messages"]) for e in w2.model.calls_for("lead")])

    tx(lambda s: runs.resume(w2.st, s, s.get(WkRun, rid), "test"))
    clk.t += 10.0
    time.sleep(2)
    lead_row = _agent(w2, rid, lead=True)[0]
    run_row = w2.db(lambda s: (s.expunge(r := s.get(WkRun, rid)), r)[1])
    helpers = [a.status for a in _agent(w2, rid, lead=False)]
    assert (lead_row.waiting_on or {}).get("tasks"), (f"the wait expired again right after resume: lead {lead_row.status} "
                                                      f"{lead_row.waiting_on} run {run_row.status} {run_row.budget} helpers {helpers}")
    assert float(lead_row.waiting_on["until"]) >= until0 + 200.0 - 1e-6, "the deadline was not moved on by the paused time"


def _run_obj(budget, status="paused", updated_at=None):
    return SimpleNamespace(id="r", started_at=1000.0, budget=dict(budget), status=status, updated_at=updated_at, pause_requested=False)


def test_resume_counts_the_paused_time_once_and_moves_the_wait_on():
    agent = SimpleNamespace(status="waiting_children", waiting_on={"tasks": ["t"], "until": 500.0})
    run = _run_obj({"paused_at": 800.0, "pause_requested_at": 790.0})
    delta = runs.mark_resumed(_Rows2([agent]), run, 900.0)
    assert delta == 100.0 and run.budget["paused_s"] == 100.0
    assert agent.waiting_on["until"] == 500.0 + (900.0 - 790.0)          # waits are frozen from the request
    assert "paused_at" not in run.budget and "pause_requested_at" not in run.budget
    again = runs.mark_resumed(_Rows2([agent]), run, 1000.0)              # a second resume (restart) adds nothing
    assert again == 0.0 and run.budget["paused_s"] == 100.0 and agent.waiting_on["until"] == 500.0 + 110.0


def test_a_run_paused_before_0_22_8_resumes_with_its_last_change_as_the_pause_start():
    # 0.22.7 wrote no pause marks: the run's last change (its pause request, updated_at) stands for the start of the pause
    agent = SimpleNamespace(status="waiting_children", waiting_on={"tasks": ["t"], "until": 500.0})
    run = _run_obj({}, updated_at=800.0)
    delta = runs.mark_resumed(_Rows2([agent]), run, 900.0, fallback=800.0)
    assert delta == 100.0 and run.budget["paused_s"] == 100.0           # the clock does not count the paused 100 s as work
    assert agent.waiting_on["until"] == 600.0


def test_approval_waits_are_not_moved_on():
    approval = SimpleNamespace(status="waiting_approval", waiting_on={"until": 500.0})
    run = _run_obj({"paused_at": 800.0})
    runs.mark_resumed(_Rows2([approval]), run, 900.0)
    assert approval.waiting_on["until"] == 500.0


class _Rows2:
    def __init__(self, agents):
        self.agents = agents

    def execute(self, _q):
        # mark_resumed only selects waiting_children agents: the filter is applied here like the database does
        return SimpleNamespace(scalars=lambda: iter([a for a in self.agents if a.status == "waiting_children"]))
