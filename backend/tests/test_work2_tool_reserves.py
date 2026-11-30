"""Work 0.22.9, review round 2 (R2): one tool-call reserve rule (journal.run_keep / agent_keep / run_closing_at).

Two checks of the same run must agree: variant A runs the closing check after EVERY call, variant B never runs it (only the
runner's own budget check decides). Both must make the same number of ordinary and saving calls, end the same way, and never
pass the limit. Limits of 1 to 3 keep nothing back; the table below states what each size keeps back."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from semechka.work import engine, journal, runner
from semechka.work.journal import agent_closing_at, clock, in_db, run_closing_at, run_keep, agent_keep, write
from semechka.work.models import WkRun, WkToolCall

from .work2_fakes import calls, call, last_user, say, w2  # noqa: F401  (w2 is a fixture)

LIMITS = [1, 2, 3, 4, 5, 10, 19, 20, 21, 119, 120, 750]


@pytest.mark.parametrize("cap", LIMITS)
def test_the_reserve_table_is_one_rule(cap):
    # a run keeps back cap // 20 (at most 6); an agent keeps back a quarter of its limit (at most 3)
    assert run_keep(cap) == min(journal.RUN_TOOL_RESERVE, cap // 20)
    assert agent_keep(cap) == min(journal.SAVE_CALLS, cap // 4)
    assert run_closing_at(cap) == cap - run_keep(cap)
    if cap <= 3:
        assert run_keep(cap) == 0 and agent_keep(cap) == 0          # limits of 1 to 3 keep nothing back


def _run_once(w2, limit: int, after_every_call: bool, monkeypatch) -> dict:
    real_closing = engine.Supervisor._tool_closing
    per_turn = 1 if limit <= 20 else 10
    monkeypatch.setattr(engine.Supervisor, "_tool_closing", lambda *a, **k: None)     # variant B: no closing check at all
    if after_every_call:                                                             # variant A: the check after every call
        orig = runner.AgentRunner._exec_call

        async def wrapped(self, snap, c, specs, be, research):
            await orig(self, snap, c, specs, be, research)

            def tx(s):
                run = s.get(WkRun, snap.run.id)
                real_closing(self.sup, s, run, dict(run.budget or {}), clock())
            await in_db(write, self.st, tx)
        monkeypatch.setattr(runner.AgentRunner, "_exec_call", wrapped)

    cid = w2.conversation(mode="full", limits={"tool_calls": limit, "steps": 1000})

    def lead(turn, m, tools):
        txt = last_user(m)
        if "budget for this work is used up" in txt:
            return say("Partial answer.")
        if "You can still save" in txt:
            return call("write_file", path=f"parts/s{turn}.md", content="saved part")
        return calls(*[("list_files", {"depth": turn * 100 + i}) for i in range(per_turn)])
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] work", strategy="single_agent")["run_id"]
    run = w2.wait_run(rid, timeout=600)

    def q(s):
        rows = list(s.execute(select(WkToolCall).where(WkToolCall.run_id == rid)).scalars())
        ok = [c.tool for c in rows if c.status == "succeeded"]
        return ok, s.get(WkRun, rid).used_tool_calls
    ok, counter = w2.db(q)
    return {"ordinary": ok.count("list_files"), "saves": ok.count("write_file"), "status": run["status"], "counter": counter}


@pytest.mark.parametrize("limit", LIMITS)
def test_the_supervisor_check_after_every_call_and_no_check_give_the_same_run(w2, limit, monkeypatch):  # noqa: F811
    a = _run_once(w2, limit, after_every_call=True, monkeypatch=monkeypatch)
    monkeypatch.undo()
    b = _run_once(w2, limit, after_every_call=False, monkeypatch=monkeypatch)
    assert a["ordinary"] + a["saves"] <= limit and a["counter"] <= limit, a   # never over the limit
    assert b["ordinary"] + b["saves"] <= limit and b["counter"] <= limit, b
    assert (a["ordinary"], a["saves"], a["status"]) == (b["ordinary"], b["saves"], b["status"]), (a, b)
    # the limit was really reached (not a run that ended early): the lead, the only caller, closes at the first of its own
    # threshold (agent_closing_at) and the run's (run_closing_at); its count must be exactly there
    assert a["counter"] == min(run_closing_at(limit), agent_closing_at(limit)), (a, limit)
