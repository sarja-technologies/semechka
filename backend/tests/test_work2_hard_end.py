"""Work 0.22.10: a run whose time ends between two turns still ends with an honest answer, whichever notices first: the lead's
own runner, or the supervisor's next check. Both orders are forced (no timing races), and no model call starts after the end."""
from __future__ import annotations

import asyncio

import pytest

from semechka.work import engine, runner

from .test_work2_stages import T0, clk  # noqa: F401  (clk is a fixture)
from .work2_fakes import call, say, w2  # noqa: F401  (w2 is a fixture)

WALL = 60


@pytest.mark.parametrize("first,starts", [("runner", "The budget ran out (time) before I could finish."),
                                          ("supervisor", "Stopped at the time limit")])
def test_a_run_whose_time_ends_between_two_turns_still_answers(w2, clk, monkeypatch, first, starts):  # noqa: F811
    cid = w2.conversation(mode="full", limits={"wall_s": WALL, "approval_timeout_s": 100000})
    state = {"over": False}
    reason_of, stages, save = runner.AgentRunner._budget_reason, engine.Supervisor._stage_tx, runner.AgentRunner._save_phase

    def budget_reason(self, snap):                       # asked before each turn, when no tool call is open
        if not state["over"] and len(w2.model.calls_for("lead")) == 2:
            state["over"] = True
            clk.t = T0 + WALL + 1.0                      # the run's hard end passes exactly between turns 2 and 3
        return reason_of(self, snap)

    def stage_tx(self, *a, **k):
        if state["over"] and first == "runner":
            return None                                  # the supervisor has not looked yet
        return stages(self, *a, **k)

    async def save_phase(self, snap, reason):
        if state["over"] and first == "supervisor":
            await asyncio.sleep(30)                      # the runner has not got any further yet
        return await save(self, snap, reason)
    monkeypatch.setattr(runner.AgentRunner, "_budget_reason", budget_reason)
    monkeypatch.setattr(engine.Supervisor, "_stage_tx", stage_tx)
    monkeypatch.setattr(runner.AgentRunner, "_save_phase", save_phase)

    def lead(turn, m, tools):
        if turn == 0:
            return call("spawn_agent", title="Part 1", brief="[[kid]] part 1", role="research")   # refused: no stage for it
        if turn == 1:
            return call("wait_for")
        return say("LEAD ANSWER.")
    w2.model.script("lead", lead)
    w2.model.script("kid", lambda t, m, tools: say("should never run"))
    rid = w2.send(cid, "[[lead]] one part")["run_id"]
    run = w2.wait_run(rid, timeout=60)
    assert state["over"], "the time never ended between the two turns"
    final = w2.messages(cid)[-1][1]
    assert final.startswith(starts), final[:200]
    assert run["status"] == "partial_success", run["status"]
    assert len(w2.model.calls_for("lead")) == 2 and w2.model.calls_for("kid") == []
