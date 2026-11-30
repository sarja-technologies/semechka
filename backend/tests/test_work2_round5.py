"""Work 0.22.9, review round 5 (steps 3-5): a cut-off answer keeps its partial text (A3); a held answer gets exactly one more turn
after a restart; a restart while a helper's call is in flight in the time close; pause and resume over the HTTP route while the
run is closing; a run with a lead and 11 helpers ends on time at 60, 600 and 7 200 s (B6); a task whose last result was partial
is final again once a later attempt finishes (A5). The clock is the fake clock of test_work2_stages; real waits are bounded."""
from __future__ import annotations

import pytest

from semechka.work import journal, runner

from .test_work2_stages import LIMITS, T0, _agent, _lead_prompts, _tasks, _workspace, clk  # noqa: F401  (clk is a fixture)
from .work_helpers import setting
from .work2_fakes import Reply, call, last_user, say, tool_results, wait_until, w2  # noqa: F401  (w2 is a fixture)


def _all(m) -> str:
    return " ".join(str(x.get("content") or "") for x in m)


def test_a_cut_off_answer_keeps_its_partial_text(w2, monkeypatch):  # noqa: F811
    orig = runner.AgentRunner._bounded_stream
    state = {"done": False}

    async def bounded(self, snap, msgs, tools, max_tokens):
        if state["done"]:
            return await orig(self, snap, msgs, tools, max_tokens)
        state["done"] = True                                   # the lead's first call has 3 s, read by this instance only
        self._time_left = lambda run, agent=None: 3.0
        try:
            return await orig(self, snap, msgs, tools, max_tokens)
        finally:
            del self.__dict__["_time_left"]
    monkeypatch.setattr(runner.AgentRunner, "_bounded_stream", bounded)
    cid = w2.conversation(mode="full")
    text = "The first part of the answer, written before the time ran out. " * 4
    w2.model.script("lead", lambda t, m, tools: Reply(text=text, chunks=60, chunk_delay=0.2) if t == 0 else say("SECOND ANSWER."))
    rid = w2.send(cid, "[[lead]] answer at length")["run_id"]
    run = w2.wait_run(rid, timeout=120)
    assert run["status"] in ("partial_success", "succeeded"), run["status"]
    assert len(w2.model.calls_for("lead")) == 2
    after_cut = " ".join(str(x.get("content") or "") for x in w2.model.calls_for("lead")[1]["messages"])
    assert "The first part of the answer" in after_cut, "the cut-off text is kept for the model's next turn"
    assert w2.messages(cid)[-1][1] == "SECOND ANSWER."


def test_a_held_answer_gets_exactly_one_more_turn_after_a_restart(w2, clk):  # noqa: F811
    cid = w2.conversation(mode="full", limits=LIMITS)

    def lead(turn, m, tools):
        if "have finished or stopped" in _all(m):
            return say("FINAL answer with the helper's results.")
        if turn == 0:
            return call("spawn_agent", title="Dig", brief="[[helper]] dig", role="research", key="helper")
        if turn == 1:
            return call("wait_for", timeout_s=500)
        return say("FIRST answer.")

    def helper(turn, m, tools):
        if "You can still save" in last_user(m):
            if not any(r.startswith("Wrote notes/helper.md") for r in tool_results(m)):
                return Reply(calls=[("write_file", {"path": "notes/helper.md", "content": "Saved findings.\n"})])
            return Reply(text="Helper done.", delay=30)
        return Reply(calls=[("list_files", {"depth": 1})], delay=0.4)

    w2.model.script("lead", lead)
    w2.model.script("helper", helper)
    rid = w2.send(cid, "[[lead]] look into it")["run_id"]
    wait_until(lambda: any(a.status == "waiting_children" for a in _agent(w2, rid, lead=True)), what="lead waits")
    clk.t = T0 + 470
    wait_until(lambda: any(r.startswith("Wrote notes/helper.md") for e in w2.model.calls_for("helper")
                           for r in tool_results(e["messages"])), what="helper saves in its stage")
    clk.t = T0 + 500
    wait_until(lambda: any(a.waiting_on and a.waiting_on.get("held") for a in _agent(w2, rid, lead=True)), what="held")
    w2.crash()
    w2.start()                                             # the held answer survives the restart
    clk.t = T0 + 525
    run = w2.wait_run(rid, timeout=90)
    assert run["status"] in ("partial_success", "succeeded"), run["status"]
    held_turns = [p for p in _lead_prompts(w2) if "have finished or stopped" in p]
    assert len(held_turns) == 1, len(held_turns)           # exactly one held-answer turn, not one per restart
    assert w2.messages(cid)[-1][1] == "FINAL answer with the helper's results."


def test_a_restart_during_the_time_close_keeps_a_helper_call_in_flight(w2, clk):  # noqa: F811
    cid = w2.conversation(mode="full", limits={"wall_s": 7200, "approval_timeout_s": 100000})

    def lead(turn, m, tools):
        if turn == 0:
            return call("spawn_agent", title="Late", brief="[[late]] write the notes", role="research", key="late")
        if turn == 1:
            return call("wait_for", timeout_s=6000)            # its wait must outlast the clock jump to the time close
        return say("LEAD DONE")

    def late(turn, m, tools):
        if turn == 0:
            return Reply(calls=[("write_file", {"path": "late.md", "content": "late notes"})], delay=3.0)
        return say("late done")
    w2.model.script("lead", lead)
    w2.model.script("late", late)
    rid = w2.send(cid, "[[lead]] start the late helper")["run_id"]
    wait_until(lambda: w2.model.calls_for("late"), what="helper first turn")
    clk.t = T0 + 4800 + 1.0                                # the time close begins while the helper's call is in flight
    w2.crash()
    w2.start()
    run = w2.wait_run(rid, timeout=120)
    assert run["status"] in ("partial_success", "succeeded"), run["status"]
    saved = w2.exec.files.get(_workspace(w2, cid), {}).get("late.md")
    assert saved == b"late notes", (saved, [(a.title, a.status, a.error) for a in w2.agents(rid)],
                                  [len(e["messages"]) for e in w2.model.calls_for("late")],
                                  [len(e["messages"]) for e in w2.model.calls_for("lead")], w2.messages(cid)[-2:], run["status"])


def test_pause_and_resume_over_http_while_the_run_is_closing(w2, clk):  # noqa: F811
    import time as _t
    cid = w2.conversation(mode="ask", limits={"wall_s": 7200, "approval_timeout_s": 100000})
    w2.model.script("lead", lambda t, m, tools: Reply(calls=[("plan_get", {})], delay=1.0) if t == 0 else say("resumed while closing"))
    clk.t = T0 + 4800 + 1.0                                # closing from the start
    rid = w2.send(cid, "[[lead]] work slowly", strategy="single_agent")["run_id"]
    wait_until(lambda: w2.model.calls_for("lead"), what="first turn")
    r = w2.api.post(f"/api/work/v2/runs/{rid}/pause")
    assert r.status_code == 200
    wait_until(lambda: w2.run(rid)["status"] == "paused", what="paused while closing")
    _t.sleep(0.5)
    assert len(w2.model.calls_for("lead")) == 1            # nothing ran while paused
    assert w2.api.post(f"/api/work/v2/runs/{rid}/resume").status_code == 200
    run = w2.wait_run(rid, timeout=120)
    assert run["status"] in ("partial_success", "succeeded"), run["status"]
    assert w2.messages(cid)[-1][1] == "resumed while closing"


@pytest.mark.parametrize("wall", [60, 600, 7200])
def test_a_lead_with_eleven_helpers_ends_on_time_with_an_answer(w2, clk, wall):  # noqa: F811
    setting(w2.api, "work2.max_running_agents", 12)
    setting(w2.api, "work2.max_running_agents_per_user", 12)
    setting(w2.api, "work2.max_parallel_agents_ceiling", 12)
    cid = w2.conversation(mode="full", limits={"wall_s": wall, "max_parallel_agents": 11, "max_agents": 14,
                                              "approval_timeout_s": 100000, "agent_steps": 200})

    def lead(turn, m, tools):
        if turn == 0:
            return Reply(calls=[("spawn_agent", {"title": f"Part {i}", "brief": f"[[kid]] part {i}", "role": "research"})
                                for i in range(1, 12)])
        if turn == 1:
            return call("wait_for")
        return say("LEAD ANSWER after the time limit.")
    w2.model.script("lead", lead)
    w2.model.script("kid", lambda t, m, tools: Reply(text="part done", delay=5000))
    rid = w2.send(cid, "[[lead]] eleven parts")["run_id"]
    # The order is fixed, so each case has one right answer (time that ends between two turns: test_work2_hard_end.py).
    if wall == 60:                                         # no stage for helpers: all are refused, and the lead answers alone
        run = w2.wait_run(rid, timeout=90)
        assert not [a for a in w2.agents(rid) if a.parent_agent_id], "a 60 s run starts no helper"
        starts = "LEAD ANSWER"
    else:                                                  # the lead is parked with its 11 helpers when the hard end passes
        wait_until(lambda: sum(1 for a in w2.agents(rid) if a.parent_agent_id) == 11
                   and any(a.status == "waiting_children" for a in _agent(w2, rid, lead=True)),
                   timeout=90, what="eleven helpers made, and the lead waits for them")
        clk.t = T0 + wall + 1.0                            # the run's hard end
        run = w2.wait_run(rid, timeout=120)
        starts = "Stopped at the time limit"
    assert run["status"] in ("partial_success", "succeeded"), run["status"]
    final = w2.messages(cid)[-1][1]
    assert final.startswith(starts), final[:200]
    assert all(a.status in ("cancelled", "succeeded", "failed") for a in w2.agents(rid) if a.parent_agent_id)


def test_a_task_partial_then_final_is_final_again(w2, monkeypatch):  # noqa: F811
    monkeypatch.setattr(journal, "backoff", lambda attempt: 0.01)      # the task's retry wait is short
    monkeypatch.setattr(runner, "backoff", lambda attempt: 0.01)       # (real clock: a retry waits on the clock)
    cid = w2.conversation(mode="full", limits=LIMITS)
    state = {"n": 0}

    def lead(turn, m, tools):
        if "have finished or stopped" in _all(m):
            return say("FINAL with the retried attempt.")
        if turn == 0:
            return call("spawn_agent", title="Dig", brief="[[helper]] dig", role="research", key="helper")
        if turn == 1:
            return call("wait_for", timeout_s=300)
        return say("FINAL with the retried attempt.")                  # answers when it is woken or held

    def helper(turn, m, tools):
        state["n"] += 1
        if state["n"] == 1:                                            # attempt 1: some words, then the engine keeps failing
            return Reply(text="Partial notes from attempt one.", calls=[("list_files", {"depth": 1})], delay=0.2)
        if state["n"] <= 5:
            return Reply(error="transient")
        return say("Second attempt complete.")
    w2.model.script("lead", lead)
    w2.model.script("helper", helper)
    rid = w2.send(cid, "[[lead]] dig, retrying if needed")["run_id"]
    run = w2.wait_run(rid, timeout=120)
    attempts = [a for a in w2.agents(rid) if a.parent_agent_id is not None]
    assert len(attempts) == 2, [(a.status, a.error) for a in attempts]
    assert attempts[0].status == "failed" and "Partial notes" in (attempts[0].result_summary or "")
    helper = next(t for t in _tasks(w2, rid) if t.key == "helper")
    assert helper.status == "succeeded" and helper.result_kind == "final", (helper.status, helper.result_kind)
    assert run["status"] == "succeeded", run["status"]
