"""Work 0.22.9: a file belongs to its TASK. Every attempt at the task may change it. While the owner's task is open, no other
task changes it, the lead included. After it ends, any agent may edit it; write and delete are for the agents above the owner
(the lead) and for tasks that depend on it. A restart does not change any of this."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from semechka.work.models import WkTask, WkToolCall

from .test_work2_engine import workspace
from .work2_fakes import Reply, call, calls, say, tool_results, wait_until, w2  # noqa: F401  (w2 is a fixture)


def _rows(w2, rid: str, agent_id: str) -> list[tuple[str, str, str]]:  # noqa: F811
    with w2.st.db.session() as s:
        rows = s.execute(select(WkToolCall).where(WkToolCall.run_id == rid, WkToolCall.agent_id == agent_id)
                         .order_by(WkToolCall.step_n, WkToolCall.idx)).scalars().all()
    return [(r.tool, r.status, (r.error or "") + " " + (r.result_summary or "")) for r in rows
            if r.tool in ("write_file", "edit_file", "delete_file")]


_NAMES = {"h": "Helper", "s": "Sibling", "own": "Owner", "other": "Other"}


def _is(a, key: str) -> bool:  # an agent of the plan task: its title is the task's title or its brief (the tag is in it)
    return (a.title or "") in (_NAMES[key], _NAMES[key].lower()) or f"[[{key}]]" in (a.title or "")


def _agent(w2, rid: str, title: str):  # noqa: F811
    return next(a for a in w2.agents(rid) if a.title == title)


def _owner_script(turn, m, tools):
    if turn == 0:
        return Reply(calls=[("write_file", {"path": "own.md", "content": "v1"})], delay=0.5)
    return Reply(text="owner done", delay=3.0)


def _other_script(turn, m, tools):
    if turn == 0:
        return Reply(calls=[("write_file", {"path": "own.md", "content": "other"})], delay=1.0)   # owner open: refused
    if turn == 1:
        return Reply(calls=[("edit_file", {"path": "own.md", "old_text": "v1", "new_text": "v2"})], delay=5.0)  # ended: allowed
    if turn == 2:
        return call("write_file", path="own.md", content="other again")                          # ended: refused
    if turn == 3:
        return call("delete_file", path="own.md")                                                 # ended: refused
    return say("other done")


def _dep_script(turn, m, tools):
    if turn == 0:
        return call("write_file", path="own.md", content="v1")       # a dependent task may write the owner's file
    return say("dep done")


def _lead_script(turn, m, tools):
    if turn == 0:
        plan = [{"key": "own", "title": "Owner", "brief": "[[own]] owner", "role": "research"},
                {"key": "other", "title": "Other", "brief": "[[other]] other", "role": "research"},
                {"key": "dep", "title": "Dep", "brief": "[[dep]] dep", "role": "research", "depends_on": ["own"]}]
        return call("plan_revise", tasks=plan, notes="three steps")
    if turn == 1:
        return Reply(calls=[("write_file", {"path": "own.md", "content": "lead"})], delay=1.0)          # open: refused
    if turn == 2:
        return Reply(calls=[("edit_file", {"path": "own.md", "old_text": "v1", "new_text": "v9"})], delay=0.2)  # open: refused
    if turn == 3:
        return call("wait_for")
    if turn == 4:
        return call("write_file", path="own.md", content="lead final")                              # ended: allowed (above)
    if turn == 5:
        return call("delete_file", path="own.md")                                                     # ended: allowed (above)
    return say("LEAD DONE")


@pytest.mark.parametrize("restart", [False, True])
def test_file_ownership_belongs_to_the_task_and_follows_the_rules(w2, restart):  # noqa: F811
    cid = w2.conversation(mode="full", limits={"max_parallel_agents": 4, "wall_s": 7200, "approval_timeout_s": 100000})
    w2.model.script("lead", _lead_script)
    w2.model.script("own", _owner_script)
    w2.model.script("other", _other_script)
    w2.model.script("dep", _dep_script)
    rid = w2.send(cid, "[[lead]] three steps")["run_id"]
    if restart:
        wait_until(lambda: any(a.title == "Owner" and a.status == "succeeded" for a in w2.agents(rid)), 120, what="owner done")
        w2.crash()
        w2.start()
    run = w2.wait_run(rid, timeout=180)
    assert run["status"] in ("succeeded", "partial_success"), run["status"]

    own, other, dep, lead = (_agent(w2, rid, "Owner"), _agent(w2, rid, "Other"), _agent(w2, rid, "Dep"),
                             next(a for a in w2.agents(rid) if a.parent_agent_id is None))
    assert dep.status == "succeeded" and _rows(w2, rid, dep.id)[0][1] == "succeeded", _rows(w2, rid, dep.id)

    o = _rows(w2, rid, other.id)
    assert o[0][1] == "failed" and "unfinished task" in o[0][2], o[0]            # open: refused, lead-independent
    assert o[1][1] == "succeeded", o[1]                                          # ended: any agent may edit
    assert o[2][1] == "failed" and "not replaced" in o[2][2], o[2]               # ended: unrelated write refused
    assert o[3][1] == "failed" and "not replaced" in o[3][2], o[3]               # ended: unrelated delete refused

    lr = _rows(w2, rid, lead.id)
    assert lr[0][1] == "failed" and "unfinished task" in lr[0][2], lr[0]         # the lead too, while open
    assert lr[1][1] == "failed" and "unfinished task" in lr[1][2], lr[1]
    assert lr[2][1] == "succeeded", lr[2]                                        # the lead, after the owner ended
    assert lr[3][1] == "succeeded", lr[3]


def test_a_retry_of_the_owner_task_may_rewrite_its_own_file(w2, monkeypatch):  # noqa: F811
    from semechka.work import runner
    monkeypatch.setattr(runner, "backoff", lambda attempt: 0.2)
    cid = w2.conversation(mode="full", limits={"wall_s": 7200, "approval_timeout_s": 100000})

    def lead(turn, m, tools):
        if turn == 0:
            return call("plan_revise", tasks=[{"key": "own", "title": "Owner", "brief": "[[own]] owner", "role": "research"}],
                        notes="one step")
        if turn == 1:
            return call("wait_for")
        return say("LEAD DONE")

    def owner(turn, m, tools):
        n = len(w2.model.calls_for("own"))           # calls so far, this one included
        if n == 1:
            return call("write_file", path="own.md", content="v1")          # attempt 1 saves, then its model keeps failing
        if n <= 1 + runner.STEP_RETRIES + 1:
            return Reply(error="transient")
        if turn == 0:
            return call("write_file", path="own.md", content="v2")          # attempt 2: the same task, so it may rewrite
        return say("owner done")
    w2.model.script("lead", lead)
    w2.model.script("own", owner)
    rid = w2.send(cid, "[[lead]] one step")["run_id"]
    run = w2.wait_run(rid, timeout=180)
    assert run["status"] in ("succeeded", "partial_success"), run["status"]
    owners = [a for a in w2.agents(rid) if a.title == "Owner"]
    assert len(owners) == 2 and [a.status for a in owners].count("failed") == 1, [(a.status, a.attempt) for a in owners]
    rows = [r for a in w2.agents(rid) if a.title == "Owner" for r in _rows(w2, rid, a.id)]
    ok = [r for r in rows if r[1] == "succeeded"]
    assert len(ok) == 2 and all("unfinished" not in r[2] and "not replaced" not in r[2] for r in rows), rows


# ---- 0.22.9 (round 5): the lead starts a file, and the helpers below it may change it ------------------------------------------
@pytest.mark.parametrize("restart", [False, True])
def test_the_lead_starts_a_file_and_a_helper_below_it_may_change_it(w2, restart):  # noqa: F811
    cid = w2.conversation(mode="full", limits={"max_parallel_agents": 3, "wall_s": 7200, "approval_timeout_s": 100000})
    plan = [{"key": "h", "title": "Helper", "brief": "[[h]] helper", "role": "research"},
            {"key": "s", "title": "Sibling", "brief": "[[s]] sibling", "role": "research"}]

    # The order is fixed by what has happened, not by delays: on a slow machine the sibling could write first. It is below the
    # lead too, so it then owned the file, and the helper's write was refused (correctly).
    def look(turn):                              # harmless work while another agent's step is not done yet
        return Reply(calls=[("list_files", {"depth": turn % 3 + 1})], delay=0.5)

    def helper_wrote():
        return any(r.startswith("Wrote app.py") for e in w2.model.calls_for("h") for r in tool_results(e["messages"]))

    def refused(tag):                            # this agent's write was refused while the helper's task was open
        return any("unfinished task" in r for e in w2.model.calls_for(tag) for r in tool_results(e["messages"]))

    def helper_ended():
        return any(_is(a, "h") and a.status == "succeeded" for a in w2.agents(w2.db(
            lambda s: s.execute(select(WkToolCall.run_id)).scalars().first())))

    def waited(m):
        return any(tc["function"]["name"] == "wait_for" for x in m for tc in (x.get("tool_calls") or []))

    def lead(turn, m, tools):
        if turn == 0:
            return call("write_file", path="app.py", content="v1")           # the lead starts the file
        if turn == 1:
            return call("plan_revise", tasks=plan, notes="two helpers")
        if not any("unfinished task" in r for r in tool_results(m)):
            return call("write_file", path="app.py", content="lead") if helper_wrote() else look(turn)   # H owns it: refused
        if not waited(m):
            return call("wait_for")
        if sum(r.startswith("Wrote app.py") for r in tool_results(m)) < 2:
            return call("write_file", path="app.py", content="lead final")   # H has ended: the lead may change it again
        return say("LEAD DONE")

    def helper(turn, m, tools):
        if turn == 0:
            return call("edit_file", path="app.py", old_text="v1", new_text="v2")                  # below: allowed
        if turn == 1:
            return call("write_file", path="app.py", content="v3")                                 # below: allowed
        return say("helper done") if refused("lead") and refused("s") else look(turn)

    def sibling(turn, m, tools):
        if not any("unfinished task" in r for r in tool_results(m)):
            return call("write_file", path="app.py", content="sibling") if helper_wrote() else look(turn)   # H owns it: refused
        if not any("not replaced" in r for r in tool_results(m)):
            return call("write_file", path="app.py", content="sibling again") if helper_ended() else look(turn)   # still refused
        return say("sibling done")
    w2.model.script("lead", lead)
    w2.model.script("h", helper)
    w2.model.script("s", sibling)
    rid = w2.send(cid, "[[lead]] start app")["run_id"]
    if restart:
        wait_until(lambda: any(_is(a, "h") and a.status == "succeeded" for a in w2.agents(rid)), 120, what="helper done")
        w2.crash()
        w2.start()
    run = w2.wait_run(rid, timeout=240)
    assert run["status"] in ("succeeded", "partial_success"), run["status"]
    helper = next(a for a in w2.agents(rid) if _is(a, "h"))
    sib = next(a for a in w2.agents(rid) if _is(a, "s"))
    lead_a = next(a for a in w2.agents(rid) if a.parent_agent_id is None)
    hr = _rows(w2, rid, helper.id)
    assert [r[1] for r in hr] == ["succeeded", "succeeded"], hr             # below the lead: edit and write both allowed
    sr = _rows(w2, rid, sib.id)
    assert sr[0][1] == "failed" and "unfinished task" in sr[0][2], sr[0]      # a sibling while the helper's task owns it
    assert sr[1][1] == "failed" and "not replaced" in sr[1][2], sr[1]         # after it ends, a sibling still may not
    lr = _rows(w2, rid, lead_a.id)
    assert lr[0][1] == "succeeded", lr[0]                                    # the lead's first write starts the file
    assert lr[1][1] == "failed" and "unfinished task" in lr[1][2], lr[1]     # the lead too, while the helper owns it
    assert lr[2][1] == "succeeded", lr[2]                                    # the lead, after the helper ended
    assert w2.exec.files[workspace(w2, cid)]["app.py"] == b"lead final"


def test_other_tasks_are_refused_while_the_owner_waits_for_a_retry(w2, monkeypatch):  # noqa: F811
    from semechka.work import journal, runner
    monkeypatch.setattr(runner, "backoff", lambda attempt: 0.01)       # the model's own retries: quick
    monkeypatch.setattr(journal, "backoff", lambda attempt: 6.0)       # the task's retry: it waits 6 s
    cid = w2.conversation(mode="full", limits={"max_parallel_agents": 2, "wall_s": 7200, "approval_timeout_s": 100000})
    plan = [{"key": "own", "title": "Owner", "brief": "[[own]] owner", "role": "research"},
            {"key": "other", "title": "Other", "brief": "[[other]] other", "role": "research"}]

    def lead(turn, m, tools):
        if turn == 0:
            return call("plan_revise", tasks=plan, notes="two")
        if turn == 1:
            return call("wait_for")
        return say("LEAD DONE")

    def owner(turn, m, tools):
        n = len(w2.model.calls_for("own"))
        if turn == 0:
            return call("write_file", path="own.md", content="v1" if n == 1 else "v2")
        if turn == 1 and n <= 5:
            return Reply(error="transient")                             # attempt 1 keeps failing: its task waits to retry
        return say("owner done")

    def other(turn, m, tools):
        if turn == 0:
            return Reply(calls=[("write_file", {"path": "own.md", "content": "other"})], delay=2.0)   # during the retry wait
        if turn == 1:
            return Reply(calls=[("write_file", {"path": "own.md", "content": "other again"})], delay=10.0)  # after it ended
        return say("other done")
    w2.model.script("lead", lead)
    w2.model.script("own", owner)
    w2.model.script("other", other)
    rid = w2.send(cid, "[[lead]] two")["run_id"]
    run = w2.wait_run(rid, timeout=240)
    assert run["status"] in ("succeeded", "partial_success"), run["status"]
    owners = [a for a in w2.agents(rid) if _is(a, "own")]
    assert len(owners) == 2, [(a.status, a.attempt) for a in owners]          # attempt 2 is a new agent on the same task
    other_a = next(a for a in w2.agents(rid) if _is(a, "other"))
    orr = _rows(w2, rid, other_a.id)
    assert orr[0][1] == "failed" and "unfinished task" in orr[0][2], orr[0]   # while the owner waits for its retry
    assert orr[1][1] == "failed" and "not replaced" in orr[1][2], orr[1]      # after the owner's second attempt ended
    assert w2.exec.files[workspace(w2, cid)]["own.md"] == b"v2"               # the owner's second attempt rewrote its file
