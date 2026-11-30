"""Work 0.22.10: (1) a helper that waits for another helper wakes when its OWN finishing stage starts, so it can save, also when
the run started closing after the wait began; (2) closing that is saved after a turn was chosen, but before its tokens are
reserved, starts no ordinary turn. Real supervisor and runners, the fake clock of test_work2_stages, and no timing races: each
step waits for the state it needs. The scripts never raise; everything is checked after the calls were recorded."""
from __future__ import annotations

import pytest

from semechka.work import journal, runner
from semechka.work.models import WkAgent, WkRun

from .test_work2_closing import _is_answer_turn, _set_closing
from .test_work2_stages import LIMITS, T0, _agent, _run, _workspace, clk  # noqa: F401  (clk is a fixture)
from .work2_fakes import Reply, call, calls, last_user, say, tool_results, wait_until, w2  # noqa: F401  (w2 is a fixture)


@pytest.mark.parametrize("kind", ["time", "tokens"])
def test_a_helper_waiting_for_another_helper_still_saves_in_its_own_stage(w2, clk, kind):  # noqa: F811
    cid = w2.conversation(mode="full", limits=LIMITS)

    def lead(turn, m, tools):
        if turn == 0:
            return calls(("spawn_agent", {"title": "Worker", "brief": "[[worker]] dig", "role": "research", "key": "worker"}),
                         ("spawn_agent", {"title": "Waiter", "brief": "[[waiter]] use the worker's result", "role": "research",
                                          "key": "waiter"}))
        if turn == 1:
            return call("wait_for", timeout_s=7000)
        return say("LEAD ANSWER.")

    def worker(turn, m, tools):
        if "You can still save" in last_user(m):
            return Reply(text="worker done", delay=90)          # still busy when the stage of both helpers ends
        return Reply(calls=[("list_files", {"depth": turn % 3 + 1})], delay=0.4)

    def waiter(turn, m, tools):
        if "You can still save" in last_user(m):
            if not any(r.startswith("Wrote notes/waiter.md") for r in tool_results(m)):
                return call("write_file", path="notes/waiter.md", content="Waiter's findings.\n")
            return say("waiter saved.")
        if turn == 0:
            return call("wait_for", ids=["worker"], timeout_s=7000)
        return Reply(calls=[("list_files", {"depth": turn % 3 + 1})], delay=0.4)
    w2.model.script("lead", lead)
    w2.model.script("worker", worker)
    w2.model.script("waiter", waiter)
    rid = w2.send(cid, "[[lead]] two parts")["run_id"]
    wait_until(lambda: any(a.status == "waiting_children" for a in _agent(w2, rid, title="Waiter"))
               and w2.model.calls_for("worker"), 60, what="the waiter waits and the worker works")
    if kind == "tokens":                                        # the run closes early, after the wait began
        clk.t = T0 + 100.0
        _set_closing(w2, rid, 100.0, "tokens")
    start, end = journal.stage(_run(w2, rid), 1)
    assert (start > 400) == (kind == "time"), (start, end)      # the closing moved the stage
    clk.t = T0 + start + 5.0                                    # inside the helpers' stage, long before its end
    saved = lambda: w2.exec.files.get(_workspace(w2, cid), {}).get("notes/waiter.md")  # noqa: E731
    try:
        wait_until(lambda: saved() is not None, 25, what="the waiter saves in its own stage")
    finally:
        seen = [(a.status, dict(a.waiting_on or {})) for a in _agent(w2, rid, title="Waiter")]
        clk.t = T0 + end + 1.0                                  # the stage ends: the worker is stopped
        run = w2.wait_run(rid, timeout=60)
    assert saved() == b"Waiter's findings.\n", seen
    assert run["status"] in ("partial_success", "succeeded"), run["status"]


def test_closing_saved_after_a_turn_was_chosen_starts_no_ordinary_turn(w2, clk, monkeypatch):  # noqa: F811
    cid = w2.conversation(mode="full", limits=LIMITS)
    orig = runner.AgentRunner._reserve_tx
    seen = {"closed_at_call": None}

    def reserve(self, s, n, *, wrap):
        if not wrap and seen["closed_at_call"] is None and len(w2.model.calls_for("lead")) == 2:
            run = s.get(WkRun, s.get(WkAgent, self.agent_id).run_id)      # as if the supervisor had just saved it
            run.budget = {**(run.budget or {}), "closing_at": journal.run_clock(run), "closing_reason": "tokens"}
            s.flush()
            seen["closed_at_call"] = 2
        return orig(self, s, n, wrap=wrap)
    monkeypatch.setattr(runner.AgentRunner, "_reserve_tx", reserve)

    def lead(turn, m, tools):
        if _is_answer_turn(m):
            return say("ANSWER.")
        return Reply(calls=[("list_files", {"depth": turn % 3 + 1})], delay=0.1)
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] dig", strategy="single_agent")["run_id"]
    run = w2.wait_run(rid, timeout=60)
    assert seen["closed_at_call"] == 2, "closing was never set between the choice and the reservation"
    after = w2.model.calls_for("lead")[2:]
    assert after and all(_is_answer_turn(e["messages"]) for e in after), [last_user(e["messages"])[:80] for e in after]
    assert run["status"] in ("partial_success", "succeeded"), run["status"]
    assert w2.messages(cid)[-1][1].startswith("ANSWER."), w2.messages(cid)[-1][1][:120]
