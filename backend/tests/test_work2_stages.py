"""Work 0.22.9: the finishing stages through the real supervisor and runners, with a fake clock that the test moves.

Budget: a 600 s wall budget (depth 2). Stages in run seconds: lead answer 525-600, depth-1 helpers 463-525, depth-2 helpers
401-463. The fake model returns at once (delay 0.4 s for helper turns, so the supervisor ticks in between); the test sets the
clock, so every decision happens at a known run second."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from semechka.work import journal
from semechka.work.models import WkAgent, WkRun, WkTask, WorkConversation

from .work2_fakes import Reply, call, calls, last_user, say, tool_results, wait_until, w2  # noqa: F401  (w2 is a fixture)

T0 = 1_000_000.0
LIMITS = {"wall_s": 600}


class Clock:
    t = T0


@pytest.fixture
def clk(monkeypatch):
    c = Clock()
    monkeypatch.setattr(journal, "_clock", lambda: c.t)
    return c


def _agent(w, rid, *, lead=False, title=None):
    def q(s):
        rows = list(s.execute(select(WkAgent).where(WkAgent.run_id == rid)).scalars())
        out = [a for a in rows if (a.parent_agent_id is None) == lead and (title is None or _title(s, a) == title)]
        s.expunge_all()
        return out
    return w.db(q)


def _title(s, a) -> str:
    t = s.get(WkTask, a.task_id) if a.task_id else None
    return t.title if t else ""


def _run(w, rid):
    return w.db(lambda s: (lambda r: (s.expunge(r), r)[1])(s.get(WkRun, rid)))


def _tasks(w, rid):
    def q(s):
        rows = list(s.execute(select(WkTask).where(WkTask.run_id == rid)).scalars())
        s.expunge_all()
        return rows
    return w.db(q)


def _workspace(w, cid) -> str:
    return w.db(lambda s: s.get(WorkConversation, cid).workspace_id)


def _lead_prompts(w) -> list[str]:
    """Every message the lead was sent, in every model call (an inbox note is not always the last one)."""
    return [" ".join(str(m.get("content") or "") for m in e["messages"]) for e in w.model.calls_for("lead")]


def test_the_lead_gets_its_held_answer_checked_once_the_helper_stops_at_its_stage_end(w2, clk):
    cid = w2.conversation(mode="full", limits=LIMITS)

    def lead(turn, m, tools):
        txt = last_user(m)
        if "have finished or stopped" in txt:
            return say("FINAL answer with the helper's results.")
        if "You can still save" in txt:
            return say("SAVED answer.")
        if turn == 0:
            return call("spawn_agent", title="Dig", brief="[[helper]] dig into the question", role="research", key="helper")
        if turn == 1:
            return call("wait_for", timeout_s=500)
        return say("FIRST answer.")

    def helper(turn, m, tools):
        if "You can still save" in last_user(m):
            if not any(r.startswith("Wrote notes/helper.md") for r in tool_results(m)):
                return Reply(calls=[("write_file", {"path": "notes/helper.md", "content": "Saved findings.\n"})])
            return Reply(text="Helper done.", delay=30)     # a slow model: still busy when its stage ends
        return Reply(calls=[("list_files", {"depth": 1})], delay=0.4)

    w2.model.script("lead", lead)
    w2.model.script("helper", helper)
    rid = w2.send(cid, "[[lead]] look into it")["run_id"]
    wait_until(lambda: any(a.status == "waiting_children" for a in _agent(w2, rid, lead=True)), what="lead waits")
    clk.t = T0 + 470                                       # the helper's stage (463-525) begins
    wait_until(lambda: any(r.startswith("Wrote notes/helper.md") for e in w2.model.calls_for("helper")
                           for r in tool_results(e["messages"])), what="helper saves in its stage")
    clk.t = T0 + 500                                       # the lead's wait times out: it answers in its own turn
    wait_until(lambda: "FIRST answer." in [t for _, t in w2.messages(cid)] or
               any(a.waiting_on and a.waiting_on.get("held") for a in _agent(w2, rid, lead=True)), what="lead answers early")
    clk.t = T0 + 525                                       # the helper's stage ends: it is stopped with its partial result
    run = w2.wait_run(rid, timeout=60)
    assert run["status"] in ("partial_success", "succeeded")
    assert clk.t <= T0 + 600
    lead_prompts = _lead_prompts(w2)
    lead_now = _agent(w2, rid, lead=True)[0]
    assert any("have finished or stopped" in p for p in lead_prompts), (
        "the held lead gets one more turn with the results", lead_now.status, lead_now.waiting_on, run["status"],
        w2.messages(cid)[-3:], [p[:60] for p in lead_prompts])
    helper = next(t for t in _tasks(w2, rid) if t.key == "helper")
    assert helper.status == "succeeded" and helper.result_kind == "partial"
    assert w2.messages(cid)[-1][1] != "FIRST answer."     # the first answer was held, not published
    assert w2.exec.files[_workspace(w2, cid)]["notes/helper.md"] == b"Saved findings.\n"


def test_a_helper_that_never_starts_ends_when_its_stage_begins_and_wakes_its_parent_then(w2, clk):
    cid = w2.conversation(mode="full", limits=LIMITS)

    def lead(turn, m, tools):
        txt = last_user(m)
        if turn == 0:
            return call("spawn_agent", title="Slow", brief="[[slow]] keep going", role="research", key="slow")
        if turn == 1:
            return call("spawn_agent", title="Late", brief="[[late]] after the slow one", role="research", key="late",
                        depends_on=["slow"])
        if turn == 2:
            return call("wait_for", ids=["late"], timeout_s=500)
        if "Not started" in txt:
            return say("Answer without the late part.")
        return say("Answer.")

    def slow(turn, m, tools):
        return Reply(calls=[("list_files", {"depth": 1})], delay=0.4)

    w2.model.script("lead", lead)
    w2.model.script("slow", slow)
    w2.model.script("late", lambda t, m, tl: say("should never run"))
    rid = w2.send(cid, "[[lead]] two parts")["run_id"]
    wait_until(lambda: any(a.status == "waiting_children" for a in _agent(w2, rid, lead=True)), what="lead waits for late")
    clk.t = T0 + 470                                       # the late helper's stage begins: it has not started
    run = w2.wait_run(rid, timeout=60)
    assert clk.t < T0 + 525, "the lead's answer came before its own stage"
    late = next(t for t in _tasks(w2, rid) if t.key == "late")
    assert late.status == "blocked" and "Not started" in (late.last_error or "")   # 0.22.9 (round 4): a task never started is blocked
    assert not w2.model.calls_for("late"), "a helper that did not start never runs"
    assert run["status"] in ("partial_success", "succeeded", "cancelled")
