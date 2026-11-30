"""Work 0.22.9, review round 2 (B2): a helper refused for its share does not use up an agent slot."""
from __future__ import annotations

from sqlalchemy import func, select

from semechka.work import runs
from semechka.work.models import WkAgent, WkRun

from .work2_fakes import call, last_user, say, tool_results, w2  # noqa: F401  (w2 is a fixture)


def test_a_helper_refused_for_its_share_takes_no_agent_slot(w2, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runs, "child_share", lambda *a, **k: None)     # every helper is refused for tokens
    cid = w2.conversation(mode="full", limits={"agents": 5})

    def lead(turn, m, tools):
        if turn == 0:
            return call("spawn_agent", title="Dig", brief="[[helper]] dig", role="research", key="helper")
        return say("answer without the helper")
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] dig")["run_id"]
    w2.wait_run(rid, timeout=30)

    def q(s):
        run = s.get(WkRun, rid)
        agents = s.execute(select(func.count()).select_from(WkAgent).where(WkAgent.run_id == rid)).scalar_one()
        children = s.execute(select(func.count()).select_from(WkAgent).where(WkAgent.run_id == rid,
                                                                           WkAgent.parent_agent_id.is_not(None))).scalar_one()
        return run.used_agents, agents, children
    used, agents, children = w2.db(q)
    assert children == 0                                              # the helper never started
    # the lead's slot is the only one in use: a refused helper must not add one (pre-fix: used 2, one of them the refused helper)
    assert used == agents, f"{used} slot(s) used for {agents} started agent(s)"
