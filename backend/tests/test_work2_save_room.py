"""Work 0.22.9, review round 3 (save room): the calls kept back for saving are shared by the agents of a run.

Rules under test (journal.py): a run keeps back run_keep(cap) = min(RUN_TOOL_RESERVE, cap // 20) calls; a helper's saving call
may use calls up to cap - lead_save_keep(cap), so the lead keeps its last calls; the lead's saving calls may use up to cap;
each agent starts at most SAVE_CALLS saving calls in its saving phase (counted in its budget, in the same transaction).
The run is closed by tool calls at once: its used calls are seeded at its closing threshold and the engine's own check closes
it, so every helper saves from its saving phase."""
from __future__ import annotations

import re

import pytest
from sqlalchemy import select

from semechka.work import journal
from semechka.work.models import WkAgent, WkRun, WkToolCall

from .work2_fakes import Reply, call, calls, say, wait_until, w2  # noqa: F401  (w2 is a fixture)
from .work_helpers import setting

HELPERS = 11           # the lead and 11 helpers make the 12 agents of a run


def _first_user(m: list[dict]) -> str:
    return next(str(x.get("content") or "") for x in m if x.get("role") == "user")


def _part_of(m: list[dict]) -> int:
    return int(re.search(r"part (\d+)", _first_user(m)).group(1))


def _saving_turns(m: list[dict]) -> int | None:
    """Model turns of the saving phase so far (None before it): the assistant turns after the first 'used up' note."""
    pos = next((i for i, x in enumerate(m) if "used up" in str(x.get("content") or "")), None)
    if pos is None:
        return None
    return sum(1 for x in m[pos:] if x.get("role") == "assistant")


def _world(w2, cap: int):
    """Settings and a profile that let 11 helpers run at once."""
    setting(w2.api, "work2.max_running_agents", 12)
    setting(w2.api, "work2.max_running_agents_per_user", 12)
    setting(w2.api, "work2.max_parallel_agents_ceiling", 12)
    return w2.conversation(mode="full", limits={"tool_calls": cap, "max_parallel_agents": HELPERS, "wall_s": 7200,
                                                "approval_timeout_s": 100000, "agent_steps": 200})


def _lead(turn, m, tools):
    if turn == 0:
        return calls(*[("spawn_agent", {"title": f"Part {i}", "brief": f"[[helper]] part {i}", "role": "research"})
                       for i in range(1, HELPERS + 1)])
    if turn == 1:
        return call("wait_for")
    if _saving_turns(m) == 0:
        return call("write_file", path="lead/final.md", content="LEAD FINAL FILE")
    return say("LEAD FINAL answer")


def _helper(turn, m, tools):
    """Ordinary calls until the run closes; then one file per helper and a text answer."""
    i = _part_of(m)
    k = _saving_turns(m)
    if k is None:
        return Reply(calls=[("list_files", {"depth": turn % 3 + 1})], delay=0.2)
    if k == 0:
        return call("write_file", path=f"parts/p{i}.md", content=f"part {i}")
    return say(f"part {i} done")


def _start_closed_run(w2, cid: str, cap: int) -> str:
    """Start the run; once the lead is parked, seed the run's used calls at its closing threshold."""
    rid = w2.send(cid, "[[lead]] research")["run_id"]
    wait_until(lambda: any(a.parent_agent_id is None and a.status == "waiting_children" for a in w2.agents(rid)), 120,
               what="lead parked")
    # every helper has started (none may still be queued when the run closes: a never-started helper is not claimed then)
    wait_until(lambda: sum(1 for a in w2.agents(rid) if a.parent_agent_id is not None and a.status == "running") >= HELPERS,
               120, what="all helpers running")
    with w2.st.db.session(write=True) as s:
        s.get(WkRun, rid).used_tool_calls = journal.run_closing_at(cap)
    return rid


def _writes(w2, rid: str) -> list[tuple[str, str, str, str]]:
    with w2.st.db.session() as s:
        rows = list(s.execute(select(WkToolCall).where(WkToolCall.run_id == rid, WkToolCall.tool == "write_file")
                              .order_by(WkToolCall.step_n, WkToolCall.idx)).scalars())
    return [(r.agent_id, r.status, r.error or "", r.result_summary or "") for r in rows]


def _run_row(w2, rid: str):
    with w2.st.db.session() as s:
        return s.get(WkRun, rid)


def _agent_of_part(w2, rid: str) -> dict[int, str]:
    out = {}
    for a in w2.agents(rid):
        if a.parent_agent_id is not None:
            m = re.search(r"part (\d+)", a.title or "", re.I)
            assert m, ("a helper's title does not name its part", a.title)
            out[int(m.group(1))] = a.id
    return out


def _finished(w2, cap: int, rid: str):
    run = w2.wait_run(rid, timeout=240)
    assert run["status"] in ("succeeded", "partial_success"), run
    with w2.st.db.session() as s:
        used = s.get(WkRun, rid).used_tool_calls
    assert used <= cap, (used, cap)
    return run, used


# ---- 750 and 300: eleven helpers with work to save when the run closes by tool calls ----------------------------------------
@pytest.mark.parametrize("cap", [750, 300])
def test_eleven_helpers_each_save_one_file_when_the_run_closes_by_tool_calls(w2, cap):  # noqa: F811
    cid = _world(w2, cap)
    w2.model.script("lead", _lead)
    w2.model.script("helper", _helper)
    rid = _start_closed_run(w2, cid, cap)
    run, used = _finished(w2, cap, rid)
    lead_id = next(a.id for a in w2.agents(rid) if a.parent_agent_id is None)
    parts = _agent_of_part(w2, rid)
    assert len(parts) == HELPERS, parts
    ok: dict[str, int] = {}
    for aid, status, err, summ in _writes(w2, rid):
        if status == "succeeded":
            ok[aid] = ok.get(aid, 0) + 1
        else:
            assert err == "budget" and summ, (aid, status, err, summ)       # a refused save says why
    failed = [i for i in parts if ok.get(parts[i], 0) != 1]
    assert not failed, ("helpers without their one saved file", failed, used)
    assert ok.get(lead_id) == 1, ok                                          # the lead saved its last file
    assert "LEAD FINAL" in w2.messages(cid)[-1][1]


def _calls_of(w2, rid: str, tool: str, agent_id: str):
    with w2.st.db.session() as s:
        rows = list(s.execute(select(WkToolCall).where(WkToolCall.run_id == rid, WkToolCall.tool == tool,
                                                      WkToolCall.agent_id == agent_id)
                              .order_by(WkToolCall.step_n, WkToolCall.idx)).scalars())
    return [(r.status, r.error or "", r.result_summary or "") for r in rows]


def _ok_by_agent(rows) -> dict[str, int]:
    out: dict[str, int] = {}
    for aid, status, _e, _s in rows:
        if status == "succeeded":
            out[aid] = out.get(aid, 0) + 1
    return out


def _refused_with_reason(rows) -> list:
    bad = [(aid, status, err, summ) for aid, status, err, summ in rows if status != "succeeded"]
    for aid, status, err, summ in bad:
        assert err == "budget" and summ, (aid, status, err, summ)
    return bad


# ---- one helper asks for ten saves in one turn: it gets SAVE_CALLS, the others keep their room ---------------------------------
def _greedy_once(turn, m, tools):
    if _part_of(m) != 1:
        return _helper(turn, m, tools)
    k = _saving_turns(m)
    if k is None:
        return Reply(calls=[("list_files", {"depth": 1})], delay=0.2)
    if k == 0:
        return calls(*[("write_file", {"path": f"greedy/a{n}.md", "content": "x"}) for n in range(10)])
    return say("part 1 done")


def test_one_helper_asking_for_ten_saves_in_one_turn_gets_three_and_the_others_keep_theirs(w2):  # noqa: F811
    cap = 750                    # room for 3 + 10 saves after the close (at 300 only 12 calls are kept back for all helpers)
    cid = _world(w2, cap)
    w2.model.script("lead", _lead)
    w2.model.script("helper", _greedy_once)
    rid = _start_closed_run(w2, cid, cap)
    _finished(w2, cap, rid)
    parts = _agent_of_part(w2, rid)
    rows = _writes(w2, rid)
    ok = _ok_by_agent(rows)
    assert ok.get(parts[1], 0) == 3, ("a helper's saves are capped at SAVE_CALLS", ok.get(parts[1]))
    greedy_refused = [r for r in _refused_with_reason(rows) if r[0] == parts[1]]
    assert len(greedy_refused) == 7 and all("saving" in r[3].lower() for r in greedy_refused), greedy_refused
    assert all(ok.get(parts[i], 0) == 1 for i in range(2, HELPERS + 1)), ok


def _greedy_split(turn, m, tools):
    if _part_of(m) != 1:
        return _helper(turn, m, tools)
    k = _saving_turns(m)
    if k is None:
        return Reply(calls=[("list_files", {"depth": 1})], delay=0.2)
    if k == 0:
        return calls(*[("write_file", {"path": f"greedy/a{n}.md", "content": "x"}) for n in range(2)])
    if k == 1:
        return Reply(calls=[("write_file", {"path": f"greedy/b{n}.md", "content": "x"}) for n in range(5)], delay=2.0)
    return say("part 1 done")


def test_a_restart_does_not_give_a_helper_more_than_its_saves_back(w2):  # noqa: F811
    cap = 750
    cid = _world(w2, cap)
    w2.model.script("lead", _lead)
    w2.model.script("helper", _greedy_split)
    rid = _start_closed_run(w2, cid, cap)
    wait_until(lambda: len(_calls_of(w2, rid, "write_file", _agent_of_part(w2, rid)[1])) >= 2, 120, what="two saves")
    w2.crash()
    w2.start()
    _finished(w2, cap, rid)
    parts = _agent_of_part(w2, rid)
    rows = _writes(w2, rid)
    assert _ok_by_agent(rows).get(parts[1], 0) == 3, "the saving count did not survive the restart"
    assert all(_ok_by_agent(rows).get(parts[i], 0) == 1 for i in range(2, HELPERS + 1))


# ---- helpers never take the lead's last calls --------------------------------------------------------------------------------
def _three_each(turn, m, tools):
    i = _part_of(m)
    k = _saving_turns(m)
    if k is None:
        return Reply(calls=[("list_files", {"depth": 1})], delay=0.2)
    if k == 0:
        return calls(*[("write_file", {"path": f"parts/p{i}-{n}.md", "content": "x"}) for n in range(3)])
    return say(f"part {i} done")


def test_helpers_never_use_the_lead_last_saving_calls(w2):  # noqa: F811
    cap = 120                    # run_keep 6, lead_save_keep 3: after the close the helpers have 117 - 114 = 3 calls
    cid = _world(w2, cap)
    w2.model.script("lead", _lead)
    w2.model.script("helper", _three_each)
    rid = _start_closed_run(w2, cid, cap)
    _finished(w2, cap, rid)
    lead_id = next(a.id for a in w2.agents(rid) if a.parent_agent_id is None)
    rows = _writes(w2, rid)
    ok = _ok_by_agent(rows)
    helper_ok = sum(v for aid, v in ok.items() if aid != lead_id)
    assert helper_ok <= 3, ("helpers took the lead's last calls", helper_ok)
    assert ok.get(lead_id) == 1, ("the lead could not save its last file", ok)
    for aid, status, err, summ in rows:
        if status != "succeeded":
            assert err == "budget" and summ, (aid, status, err, summ)


# ---- finish counts as a saving call: after its saves are used up an agent still ends with its text answer --------------------
def _finisher(turn, m, tools):
    if _part_of(m) != 2:
        return _helper(turn, m, tools)
    k = _saving_turns(m)
    if k is None:
        return Reply(calls=[("list_files", {"depth": 1})], delay=0.2)
    if k == 0:
        return calls(*[("write_file", {"path": f"parts/q{n}.md", "content": "x"}) for n in range(3)],
                     ("finish", {"result": "part 2 result"}))
    return say("part 2 text answer")


def test_a_helper_that_used_its_saves_can_still_end_with_its_text_answer(w2):  # noqa: F811
    cap = 750                    # room for all 13 saves (3 + 10); at 300 only 12 are kept back for the helpers (the next test)
    cid = _world(w2, cap)
    w2.model.script("lead", _lead)
    w2.model.script("helper", _finisher)
    rid = _start_closed_run(w2, cid, cap)
    _finished(w2, cap, rid)
    parts = _agent_of_part(w2, rid)
    with w2.st.db.session() as s:
        agent = s.get(WkAgent, parts[2])
    assert agent.status == "succeeded", agent.status
    assert "part 2 text answer" in (agent.result_summary or ""), agent.result_summary
    fin = _calls_of(w2, rid, "finish", parts[2])
    assert fin and fin[-1][0] == "failed" and fin[-1][1] == "budget", fin
    ok = _ok_by_agent(_writes(w2, rid))
    assert ok.get(parts[2], 0) == 3
    assert all(ok.get(parts[i], 0) == 1 for i in range(1, HELPERS + 1) if i != 2), ok     # nobody else lost a save


def test_when_the_helpers_ask_for_more_saves_than_are_kept_back_every_one_of_them_is_used(w2):  # noqa: F811
    cap = 300                    # run_keep 15, lead_save_keep 3: the helpers share 12 calls and ask for 13
    cid = _world(w2, cap)
    w2.model.script("lead", _lead)
    w2.model.script("helper", _finisher)
    rid = _start_closed_run(w2, cid, cap)
    _finished(w2, cap, rid)
    parts = _agent_of_part(w2, rid)
    lead_id = next(a.id for a in w2.agents(rid) if a.parent_agent_id is None)
    rows = _writes(w2, rid)
    ok = _ok_by_agent(rows)
    finished = sum(1 for c in _calls_of(w2, rid, "finish", parts[2]) if c[0] == "succeeded")
    helpers_used = sum(n for aid, n in ok.items() if aid != lead_id) + finished
    assert helpers_used == journal.run_keep(cap) - journal.lead_save_keep(cap) == 12, (helpers_used, ok, finished)
    assert all(n <= journal.SAVE_CALLS for n in ok.values()), ok
    assert ok.get(lead_id) == 1, ("the lead could not save its last file", ok)
    _refused_with_reason(rows)                   # every refused save says why


# ---- finish and write_file in an ordinary turn that starts before the run closes -------------------------------------------
# The other agents' calls take the run past run_closing_at while this agent's turn is in its model call (the model's reply is
# delayed; the test seeds the run's used calls during that delay). The agent's own call then starts after the closing.
def _seed_in_model_turn(w2, rid: str, tag: str, cap: int) -> None:  # noqa: F811
    """Seed once the agent's model call has started (its delayed reply is then in flight, and its calls are not yet run)."""
    wait_until(lambda: len(w2.model.calls_for(tag)) >= 1, 120, what="the model turn started")
    with w2.st.db.session(write=True) as s:
        s.get(WkRun, rid).used_tool_calls = journal.run_closing_at(cap)


def test_a_lead_finish_started_after_the_run_closes_still_finishes_the_run(w2):  # noqa: F811
    cap = 300
    cid = w2.conversation(mode="full", limits={"tool_calls": cap, "wall_s": 7200, "approval_timeout_s": 100000})

    def lead(turn, m, tools):
        if turn == 0:
            return Reply(calls=[("finish", {"result": "LEAD FULL ANSWER"})], delay=1.5)
        return say("unexpected extra turn")
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] finish")["run_id"]
    _seed_in_model_turn(w2, rid, "lead", cap)
    run = w2.wait_run(rid, timeout=120)
    lead_a = next(a for a in w2.agents(rid) if a.parent_agent_id is None)
    assert lead_a.status == "succeeded" and "LEAD FULL ANSWER" in (lead_a.result_summary or ""), lead_a.result_summary
    assert run["status"] == "succeeded", run["status"]
    assert len(w2.model.calls_for("lead")) == 1, "an extra model turn was given"
    assert _calls_of(w2, rid, "finish", lead_a.id)[-1][0] == "succeeded"
    assert _run_row(w2, rid).used_tool_calls <= cap


def test_a_helper_finish_started_after_the_run_closes_still_finishes_it(w2):  # noqa: F811
    cap = 300
    cid = w2.conversation(mode="full", limits={"tool_calls": cap, "max_parallel_agents": 2, "wall_s": 7200,
                                              "approval_timeout_s": 100000})

    def lead(turn, m, tools):
        if turn == 0:
            return call("spawn_agent", title="Part 1", brief="[[helper]] part 1", role="research")
        if turn == 1:
            return call("wait_for")
        return say("LEAD FINAL")

    def helper(turn, m, tools):
        if turn == 0:
            return Reply(calls=[("finish", {"result": "PART 1 FULL ANSWER"})], delay=1.5)
        return say("unexpected extra turn")
    w2.model.script("lead", lead)
    w2.model.script("helper", helper)
    rid = w2.send(cid, "[[lead]] research")["run_id"]
    _seed_in_model_turn(w2, rid, "helper", cap)
    run = w2.wait_run(rid, timeout=120)
    h = next(a for a in w2.agents(rid) if a.parent_agent_id is not None)
    assert h.status == "succeeded" and "PART 1 FULL ANSWER" in (h.result_summary or ""), (h.status, h.result_summary)
    assert len(w2.model.calls_for("helper")) == 1, "an extra model turn was given"
    assert _calls_of(w2, rid, "finish", h.id)[-1][0] == "succeeded"
    assert run["status"] in ("succeeded", "partial_success"), run["status"]
    assert _run_row(w2, rid).used_tool_calls <= cap


def test_write_file_in_an_ordinary_turn_cannot_use_the_saving_calls_and_is_saved_later(w2):  # noqa: F811
    cap = 300
    cid = w2.conversation(mode="full", limits={"tool_calls": cap, "max_parallel_agents": 2, "wall_s": 7200,
                                              "approval_timeout_s": 100000})

    def lead(turn, m, tools):
        if turn == 0:
            return call("spawn_agent", title="Part 1", brief="[[helper]] part 1", role="research")
        if turn == 1:
            return call("wait_for")
        return say("LEAD FINAL")

    def helper(turn, m, tools):
        k = _saving_turns(m)
        if k is None:                                   # ordinary turn 0: a write, delayed so the run can close first
            return Reply(calls=[("write_file", {"path": "parts/w.md", "content": "x"})], delay=1.5)
        if k == 0:
            return call("write_file", path="parts/w.md", content="x")
        return say("part 1 done")
    w2.model.script("lead", lead)
    w2.model.script("helper", helper)
    rid = w2.send(cid, "[[lead]] research")["run_id"]
    _seed_in_model_turn(w2, rid, "helper", cap)
    run = w2.wait_run(rid, timeout=120)
    h = next(a for a in w2.agents(rid) if a.parent_agent_id is not None)
    writes = _calls_of(w2, rid, "write_file", h.id)
    assert len(writes) == 2, writes
    assert writes[0][0] == "failed" and writes[0][1] == "budget", ("an ordinary write took a saving call", writes[0])
    assert writes[1][0] == "succeeded", writes[1]
    assert h.status == "succeeded" and run["status"] in ("succeeded", "partial_success")
    assert _run_row(w2, rid).used_tool_calls <= cap
