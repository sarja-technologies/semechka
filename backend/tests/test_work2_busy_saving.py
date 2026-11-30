"""Work 0.22.9: a model engine that is busy (or fails for a moment) when an agent has to save and answer. A refused call that
brought nothing back does not use up a saving turn, the answer is tried again too, and the agent always ends with a result
(never 'failed') when the engine does not come back. Real supervisor and runners."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from semechka.work import journal, runner
from semechka.work.models import WkRun

from .test_work2_engine import workspace
from .work2_fakes import Reply, call, say, tool_results, wait_until, w2  # noqa: F401  (w2 is a fixture)

NOTE = "You can still save"


def _close(w) -> None:
    """The test's only run starts closing, the way the engine's tool-call closing records it."""
    with w.st.db.session(write=True) as s:
        run = s.execute(select(WkRun)).scalars().one()
        run.budget = {**(run.budget or {}), "closing_at": journal.run_clock(run), "closing_reason": "tool calls"}


def _notes(m) -> int:
    return sum(NOTE in str(x.get("content") or "") for x in m)


def _limits() -> dict:
    return {"wall_s": 7200, "approval_timeout_s": 100000}


def _saved(m) -> bool:
    return any(r.startswith("Wrote notes.md") for r in tool_results(m))


@pytest.mark.parametrize("kind", ["busy", "transient"])
def test_refused_calls_do_not_use_up_the_saving_turns(w2, monkeypatch, kind):  # noqa: F811
    monkeypatch.setattr(runner, "BUSY_POLL_S", 0.01)
    cid = w2.conversation(mode="full", limits=_limits())
    state = {"refused": 0}

    def lead(turn, m, tools):
        if turn == 0:
            _close(w2)
            return Reply(calls=[("list_files", {"depth": 1})], usage=(1000, 100))
        if state["refused"] < 20:
            state["refused"] += 1
            return Reply(error=kind)
        if not _saved(m):
            return Reply(calls=[("write_file", {"path": "notes.md", "content": "unsaved work"})], usage=(1000, 100))
        return Reply(text="ANSWER", usage=(1000, 100))
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] work", strategy="single_agent")["run_id"]
    run = w2.wait_run(rid, timeout=120)
    assert run["status"] == "partial_success", run["status"]
    assert w2.exec.files.get(workspace(w2, cid), {}).get("notes.md") == b"unsaved work"
    assert w2.messages(cid)[-1][1].startswith("ANSWER"), w2.messages(cid)[-1][1]
    assert _notes(w2.model.calls_for("lead")[-1]["messages"]) == journal.SAVE_TURNS      # one note per saving turn, no more
    assert run["counters"]["tokens_in"] + run["counters"]["tokens_out"] == 3 * 1100      # the refused calls cost nothing


def test_the_answer_is_tried_again_when_the_engine_is_busy(w2, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runner, "BUSY_POLL_S", 0.01)
    cid = w2.conversation(mode="full", limits=_limits())
    state = {"refused": 0}

    def lead(turn, m, tools):
        if turn == 0:
            _close(w2)
            return call("list_files", depth=1)
        if tools:                                                    # both saving turns save a file
            return call("write_file", path=f"part-{turn}.md", content=f"part {turn}")
        if state["refused"] < 20:                                    # the answer turn offers no tools
            state["refused"] += 1
            return Reply(error="busy")
        return say("FINAL ANSWER")
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] work", strategy="single_agent")["run_id"]
    run = w2.wait_run(rid, timeout=120)
    assert state["refused"] == 20
    assert run["status"] == "partial_success", run["status"]
    assert w2.messages(cid)[-1][1].startswith("FINAL ANSWER"), w2.messages(cid)[-1][1]
    assert set(w2.exec.files[workspace(w2, cid)]) == {"part-1.md", "part-2.md"}


def test_an_engine_that_stays_busy_ends_with_a_partial_result_not_a_failure(w2, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runner, "BUSY_POLL_S", 0.05)
    monkeypatch.setattr(runner, "BUSY_WAIT_S", 0.01)
    cid = w2.conversation(mode="full", limits=_limits())

    def lead(turn, m, tools):
        if turn == 0:
            _close(w2)
            return Reply(text="Where I got to.", calls=[("write_file", {"path": "notes.md", "content": "v1"})])
        return Reply(error="busy")
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] work", strategy="single_agent")["run_id"]
    run = w2.wait_run(rid, timeout=60)
    assert run["status"] == "partial_success", run["status"]
    final = w2.messages(cid)[-1][1]
    assert "Where I got to." in final and "notes.md" in final, final


@pytest.mark.parametrize("kind", ["permanent", "unavailable", "context_overflow"])
def test_another_model_error_in_a_saving_turn_still_leads_to_an_answer(w2, kind):  # noqa: F811
    cid = w2.conversation(mode="full", limits=_limits())

    def lead(turn, m, tools):
        if turn == 0:
            _close(w2)
            return call("list_files", depth=1)
        return Reply(error=kind) if tools else say("ANSWER AT THE END")
    w2.model.script("lead", lead)
    w2.caps.models = w2.caps.models[:1]                              # no other model to switch to
    rid = w2.send(cid, "[[lead]] work", strategy="single_agent")["run_id"]
    run = w2.wait_run(rid, timeout=60)
    assert run["status"] == "partial_success", run["status"]
    assert w2.messages(cid)[-1][1].startswith("ANSWER AT THE END"), w2.messages(cid)[-1][1]


def test_close_to_its_deadline_an_agent_does_not_wait_for_the_engine(w2, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runner, "BUSY_POLL_S", 0.01)
    monkeypatch.setattr(runner.AgentRunner, "_time_left", staticmethod(lambda run, agent=None: 20.0))
    cid = w2.conversation(mode="full", limits=_limits())

    def lead(turn, m, tools):
        if turn == 0:
            _close(w2)
            return call("list_files", depth=1)
        return Reply(error="busy")
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] work", strategy="single_agent")["run_id"]
    run = w2.wait_run(rid, timeout=60)
    assert run["status"] == "partial_success", run["status"]
    assert len(w2.model.calls_for("lead")) == 1 + journal.SAVE_TURNS + 1       # no repeats: each turn is tried once


def test_a_restart_while_waiting_for_the_engine_keeps_the_saving_turns(w2, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runner, "BUSY_POLL_S", 1.0)
    cid = w2.conversation(mode="full", limits=_limits())
    state = {"busy": True}

    def lead(turn, m, tools):
        if turn == 0:
            _close(w2)
            return call("list_files", depth=1)
        if state["busy"]:
            return Reply(error="busy")
        if not _saved(m):
            return call("write_file", path="notes.md", content="unsaved work")
        return say("ANSWER")
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] work", strategy="single_agent")["run_id"]
    wait_until(lambda: len(w2.model.calls_for("lead")) >= 4, 30, what="three refused saving calls")
    w2.crash()
    state["busy"] = False
    w2.start()
    run = w2.wait_run(rid, timeout=120)
    assert run["status"] == "partial_success", run["status"]
    assert w2.exec.files.get(workspace(w2, cid), {}).get("notes.md") == b"unsaved work"
    assert w2.messages(cid)[-1][1].startswith("ANSWER"), w2.messages(cid)[-1][1]
    assert _notes(w2.model.calls_for("lead")[-1]["messages"]) <= journal.SAVE_TURNS
