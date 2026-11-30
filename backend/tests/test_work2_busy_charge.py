"""Work 0.22.9 (review round 5): a model call that fails with no usage is not charged the whole reservation. Only a call that
was cut off at the deadline after its request was sent is. A busy engine, transient errors and a call that never started cost
nothing; an error after some output costs what an interruption costs. The real supervisor and runner run every case."""
from __future__ import annotations

import re

from semechka.work import runner
from semechka.work.journal import est_tokens
from semechka.work.models import WkRun

from .work2_fakes import Reply, call, calls, say, tool_results, w2  # noqa: F401  (w2 is a fixture)


def _part(m) -> int:
    return int(re.search(r"part (\d+)", next(str(x.get("content") or "") for x in m if x.get("role") == "user")).group(1))


def _agent_row(w2, rid, title=None):  # noqa: F811
    return next(a for a in w2.agents(rid) if (title is None and a.parent_agent_id is None) or (title and a.title == title))


def _run_row(w2, rid):  # noqa: F811
    with w2.st.db.session() as s:
        return s.get(WkRun, rid)


def _kid_after(n_errors: int, kind: str):
    state = {"n": 0}

    def script(turn, m, tools):
        state["n"] += 1
        if state["n"] <= n_errors:
            return Reply(error=kind)
        return Reply(text="done", usage=(1000, 200))
    return script


def test_a_hundred_busy_replies_then_a_normal_one_charge_only_the_real_call(w2, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runner, "BUSY_POLL_S", 0.01)
    cid = w2.conversation(mode="full")
    w2.model.script("lead", _kid_after(100, "busy"))
    rid = w2.send(cid, "[[lead]] answer")["run_id"]
    run = w2.wait_run(rid, timeout=120)
    assert run["status"] == "succeeded", run["status"]
    lead = _agent_row(w2, rid)
    assert (lead.used_tokens_in, lead.used_tokens_out) == (1000, 200), (lead.used_tokens_in, lead.used_tokens_out)
    row = _run_row(w2, rid)
    assert (row.used_tokens_in, row.used_tokens_out) == (1000, 200), (row.used_tokens_in, row.used_tokens_out)


def test_transient_errors_up_to_the_retry_limit_then_a_normal_reply_cost_nothing(w2, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runner, "backoff", lambda attempt: 0.01)
    cid = w2.conversation(mode="full")
    w2.model.script("lead", _kid_after(runner.STEP_RETRIES, "transient"))
    rid = w2.send(cid, "[[lead]] answer")["run_id"]
    assert w2.wait_run(rid, timeout=120)["status"] == "succeeded"
    lead = _agent_row(w2, rid)
    assert (lead.used_tokens_in, lead.used_tokens_out) == (1000, 200), (lead.used_tokens_in, lead.used_tokens_out)


def test_three_agents_sharing_a_busy_model_each_pay_only_their_own_calls(w2, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runner, "BUSY_POLL_S", 0.01)
    cid = w2.conversation(mode="full", limits={"max_parallel_agents": 3})
    counts: dict[int, int] = {}

    def kid(turn, m, tools):
        i = _part(m)
        counts[i] = counts.get(i, 0) + 1
        if counts[i] <= 15:
            return Reply(error="busy")
        return Reply(text=f"part {i} done", usage=(1000, 200))

    def lead(turn, m, tools):
        if turn == 0:
            return Reply(calls=[("spawn_agent", {"title": f"Part {i}", "brief": f"[[kid]] part {i}", "role": "research"})
                                for i in (1, 2, 3)], usage=(500, 50))
        if turn == 1:
            return Reply(calls=[("wait_for", {})], usage=(500, 50))
        return Reply(text="LEAD FINAL", usage=(500, 50))
    w2.model.script("lead", lead)
    w2.model.script("kid", kid)
    rid = w2.send(cid, "[[lead]] three")["run_id"]
    run = w2.wait_run(rid, timeout=180)
    assert run["status"] == "succeeded", run["status"]
    helpers = [a for a in w2.agents(rid) if a.parent_agent_id is not None]
    assert len(helpers) == 3 and all(a.status == "succeeded" for a in helpers), [a.status for a in helpers]
    for a in helpers:
        assert (a.used_tokens_in, a.used_tokens_out) == (1000, 200), (a.title, a.used_tokens_in, a.used_tokens_out)
    row = _run_row(w2, rid)
    assert (row.used_tokens_in, row.used_tokens_out) == (1500 + 3000, 150 + 600), (row.used_tokens_in, row.used_tokens_out)


def test_busy_retries_never_close_the_run_or_partial_its_result(w2, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runner, "BUSY_POLL_S", 0.01)
    cid = w2.conversation(mode="full", limits={"max_parallel_agents": 2})

    def lead(turn, m, tools):
        if turn == 0:
            return call("spawn_agent", title="Part 1", brief="[[kid]] part 1", role="research")
        if turn == 1:
            return call("wait_for")
        return say("LEAD FINAL")
    w2.model.script("lead", lead)
    w2.model.script("kid", _kid_after(60, "busy"))
    rid = w2.send(cid, "[[lead]] one")["run_id"]
    run = w2.wait_run(rid, timeout=180)
    assert run["status"] == "succeeded", run["status"]
    assert (_run_row(w2, rid).budget or {}).get("closing_at") is None


def test_an_error_after_some_output_costs_what_an_interruption_costs(w2, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runner, "backoff", lambda attempt: 0.01)
    cid = w2.conversation(mode="full")
    partial = "This answer was started before the engine failed"
    state = {"n": 0}

    def lead(turn, m, tools):
        state["n"] += 1
        if state["n"] == 1:
            return Reply(text=partial, error="transient")
        return Reply(text="done", usage=(1000, 200))
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] answer")["run_id"]
    assert w2.wait_run(rid, timeout=120)["status"] == "succeeded"
    lead_a = _agent_row(w2, rid)
    assert lead_a.used_tokens_out == 200 + est_tokens(partial), (lead_a.used_tokens_out, est_tokens(partial))
    assert lead_a.used_tokens_in > 1000                  # the failed call's prompt is charged, as an interruption's is


def test_a_deadline_already_passed_at_the_start_of_a_call_charges_nothing(w2, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runner, "BUSY_POLL_S", 0.01)
    cid = w2.conversation(mode="full")
    real = runner.AgentRunner._time_left
    state = {"n": 0}

    def time_left(run, agent=None):
        state["n"] += 1
        return 0.0 if state["n"] == 1 else real(run, agent)     # the first call finds no time left, the next has plenty
    monkeypatch.setattr(runner.AgentRunner, "_time_left", staticmethod(time_left))
    w2.model.script("lead", _kid_after(0, "busy"))
    rid = w2.send(cid, "[[lead]] answer")["run_id"]
    assert w2.wait_run(rid, timeout=120)["status"] in ("succeeded", "partial_success")
    assert len(w2.model.calls_for("lead")) == 1          # the unsent call never reached the model
    lead_a = _agent_row(w2, rid)
    assert (lead_a.used_tokens_in, lead_a.used_tokens_out) == (1000, 200), (lead_a.used_tokens_in, lead_a.used_tokens_out)
