"""Work 0.22.9 (review round 5, A.3): the closing-based partial rule in finish_run. Once the run is closing, a call refused by a
limit, or a failed spawn, plan_revise or propose_plan, makes the result partial_success even when the lead finishes normally.
Before closing these do not. A run that finishes while closing with no refusal is succeeded. Real supervisor, real runner."""
from __future__ import annotations

from semechka.work import journal
from semechka.work.models import WkRun

from .test_work2_stages import T0, clk  # noqa: F401  (clk is a fixture)
from .work2_fakes import call, say, w2  # noqa: F401  (w2 is a fixture)

BLOCK = 4800.0      # the time close of a 7 200 s run


def _close_by_time(clk) -> None:
    clk.t = T0 + BLOCK + 1.0


def _close_by_tools(w, rid) -> None:
    with w.st.db.session(write=True) as s:
        run = s.get(WkRun, rid)
        run.budget = {**(run.budget or {}), "closing_at": journal.run_clock(run), "closing_reason": "tool calls"}


def test_a_spawn_refused_by_the_time_close_makes_the_run_partial(w2, clk):  # noqa: F811
    cid = w2.conversation(mode="full", limits={"wall_s": 7200, "approval_timeout_s": 100000})

    def lead(turn, m, tools):
        if turn == 0:
            _close_by_time(clk)                                  # the block begins before the lead's spawn is started
            return call("spawn_agent", title="Late", brief="[[late]] too late", role="research")
        return say("LEAD DONE")
    w2.model.script("lead", lead)
    w2.model.script("late", lambda t, m, tools: say("late result"))
    rid = w2.send(cid, "[[lead]] start late work")["run_id"]
    run = w2.wait_run(rid, timeout=120)
    assert run["status"] == "partial_success", run["status"]
    assert not any(a.title == "Late" and a.status == "succeeded" for a in w2.agents(rid))


def test_a_lead_that_finishes_while_closing_without_a_refusal_succeeds(w2, clk):  # noqa: F811
    cid = w2.conversation(mode="full", limits={"wall_s": 7200, "approval_timeout_s": 100000})

    def lead(turn, m, tools):
        if turn == 0:
            _close_by_time(clk)
        return say("LEAD DONE")
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] answer quickly")["run_id"]
    run = w2.wait_run(rid, timeout=120)
    assert run["status"] == "succeeded", run["status"]


def test_a_refused_call_while_closing_by_tool_calls_makes_the_run_partial(w2):  # noqa: F811
    cid = w2.conversation(mode="full")
    state = {"closed": False}

    def lead(turn, m, tools):
        if turn == 0:
            return call("write_file", path="x.md", content="before")
        if not state["closed"]:
            state["closed"] = True
            _close_by_tools(w2, rid_box["rid"])
        if turn == 1:
            return call("write_file", path="y.md", content="after")   # ordinary call while closing: refused by the limit
        return say("LEAD DONE")
    rid_box = {}
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] write two files")["run_id"]
    rid_box["rid"] = rid
    run = w2.wait_run(rid, timeout=120)
    assert run["status"] == "partial_success", run["status"]


def test_a_failed_spawn_before_closing_leaves_the_status_unchanged(w2):  # noqa: F811
    cid = w2.conversation(mode="full")

    def lead(turn, m, tools):
        if turn == 0:
            return call("spawn_agent", title="Extra", role="research")       # no brief: invalid arguments, no task is made
        return say("LEAD DONE")
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] try to spawn")["run_id"]
    run = w2.wait_run(rid, timeout=120)
    assert run["status"] == "succeeded", run["status"]
    spawn = [c for c in w2.db(lambda s: s.query(__import__("semechka.work.models", fromlist=["WkToolCall"]).WkToolCall).all())
             if c.tool == "spawn_agent"]
    assert spawn and spawn[0].status == "failed", [(c.tool, c.status) for c in spawn]


def test_a_refused_save_alone_does_not_make_the_run_partial(w2):  # noqa: F811
    cid = w2.conversation(mode="full")

    def lead(turn, m, tools):
        if turn == 0:
            return call("write_file", path="../outside.md", content="refused save")       # refused: not a workspace path
        return say("LEAD DONE")
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] save one file")["run_id"]
    run = w2.wait_run(rid, timeout=120)
    assert run["status"] == "succeeded", run["status"]
