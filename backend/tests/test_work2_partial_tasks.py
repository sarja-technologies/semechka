"""Work 0.22.9: a run is partial only for tasks that failed or were blocked, tasks still open when the lead finished, or results
that are partial. Tasks dropped on purpose (a redirect, a plan revision that removes them, cancel_agent) do not make it partial."""
from __future__ import annotations

import re

import pytest

from semechka.work.models import WkTask

from .work2_fakes import Reply, call, calls, say, tool_results, wait_until, w2  # noqa: F401  (w2 is a fixture)


def _spawned_id(m) -> str:
    return re.search(r"wa_[0-9a-f]+", " ".join(str(x.get("content") or "") for x in m if x.get("role") == "tool")).group(0)


def _tasks(w2, rid: str) -> dict[str, str]:
    with w2.st.db.session() as s:
        return {t.title: t.status for t in s.query(WkTask).filter(WkTask.run_id == rid).all()}


def test_a_redirect_that_skips_pending_tasks_still_succeeds(w2):  # noqa: F811
    cid = w2.conversation(mode="full")
    plan = [{"key": "a", "title": "Slow", "brief": "[[slow]] collect", "role": "research"},
            {"key": "b", "title": "Later", "brief": "[[nxt]] analyse", "role": "research", "depends_on": ["a"]}]

    def lead(turn, m, tools):
        if turn == 0:
            return call("plan_revise", tasks=plan, notes="two steps")
        if turn == 1:
            return call("wait_for")
        return say("LEAD DONE")
    w2.model.script("lead", lead)
    w2.model.script("slow", lambda t, m, tools: Reply(text="slow result", delay=2.0))
    w2.model.script("nxt", lambda t, m, tools: say("never"))
    rid = w2.send(cid, "[[lead]] two steps")["run_id"]
    wait_until(lambda: _tasks(w2, rid).get("Slow") == "running", what="the slow task running")
    w2.send(cid, "change of plan", kind="redirect")
    run = w2.wait_run(rid, timeout=60)
    assert _tasks(w2, rid).get("Later") == "skipped"
    assert run["status"] == "succeeded", run["status"]


def test_a_plan_revision_that_removes_a_pending_task_still_succeeds(w2):  # noqa: F811
    cid = w2.conversation(mode="full")
    both = [{"key": "a", "title": "Slow", "brief": "[[slow]] collect", "role": "research"},
            {"key": "b", "title": "Removed", "brief": "[[nxt]] analyse", "role": "research", "depends_on": ["a"]}]
    only_a = both[:1]

    def lead(turn, m, tools):
        if turn == 0:
            return call("plan_revise", tasks=both, notes="two steps")
        if turn == 1:
            return call("plan_revise", tasks=only_a, notes="one step")
        if turn == 2:
            return call("wait_for")
        return say("LEAD DONE")
    w2.model.script("lead", lead)
    w2.model.script("slow", lambda t, m, tools: Reply(text="slow result", delay=1.0))
    w2.model.script("nxt", lambda t, m, tools: say("never"))
    rid = w2.send(cid, "[[lead]] two steps")["run_id"]
    run = w2.wait_run(rid, timeout=60)
    assert _tasks(w2, rid).get("Removed") == "cancelled"
    assert run["status"] == "succeeded", run["status"]


def test_cancel_agent_on_a_running_helper_still_succeeds(w2):  # noqa: F811
    cid = w2.conversation(mode="full")

    def lead(turn, m, tools):
        if turn == 0:
            return call("spawn_agent", title="Slow", brief="[[slow]] collect", role="research")
        if turn == 1:
            return call("cancel_agent", agent_id=_spawned_id(m))
        if turn == 2:
            return call("wait_for")
        return say("LEAD DONE")
    w2.model.script("lead", lead)
    w2.model.script("slow", lambda t, m, tools: Reply(text="slow result", delay=30.0))
    rid = w2.send(cid, "[[lead]] cancel it")["run_id"]
    run = w2.wait_run(rid, timeout=90)
    assert run["status"] == "succeeded", run["status"]


def test_a_task_still_open_when_the_lead_finishes_makes_the_run_partial(w2):  # noqa: F811
    cid = w2.conversation(mode="full")

    def lead(turn, m, tools):
        if turn == 0:
            return call("spawn_agent", title="Slow", brief="[[slow]] collect", role="research")
        return say("LEAD DONE")
    w2.model.script("lead", lead)
    w2.model.script("slow", lambda t, m, tools: Reply(text="slow result", delay=30.0))
    rid = w2.send(cid, "[[lead]] finish now")["run_id"]
    run = w2.wait_run(rid, timeout=90)
    assert run["status"] == "partial_success", run["status"]


def test_a_task_the_server_could_not_start_makes_the_run_partial(w2):  # noqa: F811
    cid = w2.conversation(mode="full", limits={"max_agents": 2})      # the lead and one helper only

    def lead(turn, m, tools):
        if turn == 0:
            return calls(("spawn_agent", {"title": "One", "brief": "[[kid]] one", "role": "research"}),
                         ("spawn_agent", {"title": "Two", "brief": "[[kid]] two", "role": "research"}))
        if turn == 1:
            return call("wait_for")
        return say("LEAD DONE")
    w2.model.script("lead", lead)
    w2.model.script("kid", lambda t, m, tools: say("kid done"))
    rid = w2.send(cid, "[[lead]] two")["run_id"]
    run = w2.wait_run(rid, timeout=60)
    assert run["status"] == "partial_success", run["status"]
