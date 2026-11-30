"""Work 0.22.9, review round 2 (R3): a parent that ran out of ITS OWN model turns, while the run is not closing, is told that
(not "this run is closing") when its live helper finishes."""
from __future__ import annotations

from semechka.work.models import WkAgent  # noqa: F401

from .work2_fakes import Reply, call, calls, last_user, say, w2  # noqa: F401  (w2 is a fixture)


def _said(m) -> str:
    return " ".join(str(x.get("content") or "") for x in m)


def test_a_parent_out_of_its_own_model_turns_is_told_its_own_reason(w2):  # noqa: F811
    cid = w2.conversation(mode="full")          # the lead's own model turns (2 x agent_steps) run out; the run's limits do not

    def lead(turn, m, tools):
        if "Your helpers have finished" in _said(m):
            return say("LEAD FINAL")
        if turn == 0:
            return call("spawn_agent", title="Dig", brief="[[helper]] dig", role="research", key="helper")
        return call("list_files", depth=turn)

    def helper(turn, m, tools):
        return Reply(text="H-DONE", delay=25.0)           # live until the lead has used its own model turns (80 = 2 x agent_steps)
    w2.model.script("lead", lead)
    w2.model.script("helper", helper)
    rid = w2.send(cid, "[[lead]] dig")["run_id"]
    w2.wait_run(rid, timeout=120)
    notices = [str(x.get("content")) for e in w2.model.calls_for("lead") for x in e["messages"]
               if "Your helpers have finished" in str(x.get("content"))]
    assert len(notices) == 1, notices                                   # the parent is woken once
    assert "budget is used up (model turns)" in notices[0], notices[0]  # its own reason, not the run's
    assert "closing" not in notices[0], notices[0]
