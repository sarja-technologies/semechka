"""Work 0.22.9 (B3): the order of saves across agents. A save's place in a run is its event ID (the highest ID among its
tool_call, tool_result and approval_resolved events), not its agent's step number. Calls without events (saved before the
upgrade) come first, in the order of their finish time, then step, then index. The rows are written straight into the
database, so each rule is tested on its own; the events' payloads are encrypted like the real ones."""
from __future__ import annotations

import json

import pytest

from semechka.work import runs
from semechka.work.journal import enc
from semechka.work.models import WkAgent, WkEvent, WkRun, WkToolCall

from .work2_fakes import w2  # noqa: F401  (w2 is a fixture: it gives the app's store and its database)

ORG = "org_save_order"


def _run_with_agents(st):
    with st.db.session(write=True) as s:
        run = WkRun(org_id=ORG, user_id="u1", profile_id="p1", conversation_id="c1", status="running")
        s.add(run)
        s.flush()
        lead = WkAgent(run_id=run.id, parent_agent_id=None, depth=0, role="lead", status="succeeded", title="Lead")
        s.add(lead)
        s.flush()
        ids = {"lead": lead.id}
        for name in ("helper", "sibling"):
            a = WkAgent(run_id=run.id, parent_agent_id=lead.id, depth=1, role="research", status="succeeded", title=name)
            s.add(a)
            s.flush()
            ids[name] = a.id
        return run.id, ids


def _call(st, s, rid, aid, step, tool, path, status, *, finished=0.0, error="", summary="") -> int:
    tc = WkToolCall(run_id=rid, agent_id=aid, step_n=step, idx=0, tool=tool, status=status, finished_at=finished,
                    error=error, result_summary=summary, call_id=f"c{rid}{aid}{step}",
                    args_enc=enc(st, ORG, json.dumps({"path": path})))
    s.add(tc)
    s.flush()
    return tc.id


def _event(st, s, rid, aid, type_: str, tool_call_id: str) -> None:
    """An event with its real shape: an encrypted payload that names the call."""
    s.add(WkEvent(run_id=rid, agent_id=aid, type=type_,
                  payload_enc=enc(st, ORG, json.dumps({"type": type_, "tool_call_id": tool_call_id}))))
    s.flush()


def _saved_by_events(st, rid, ids, ops):
    """ops: (agent, step, tool, path, status, error, summary, finished_at) in the order their events were written."""
    with st.db.session(write=True) as s:
        for agent, step, tool, path, status, error, summary, finished in ops:
            tcid = _call(st, s, rid, ids[agent], step, tool, path, status, finished=finished, error=error, summary=summary)
            _event(st, s, rid, ids[agent], "tool_call", tcid)
            _event(st, s, rid, ids[agent], "tool_result", tcid)


def _read(st, rid):
    with st.db.session() as s:
        run = s.get(WkRun, rid)
        return (runs.written_files(st, s, run), runs.not_saved(st, s, run),
                {p: runs.file_owner(st, s, run, p) for p in ("f.md",)})


def test_a_helper_failure_at_its_step_10_before_the_lead_saves_at_its_step_2(w2):  # noqa: F811
    st = w2.st
    rid, ids = _run_with_agents(st)
    # the helper's save is refused at its step 10; the lead saves the same file afterwards, at its step 2. The clock says the
    # opposite of the event order: the helper's call finished later.
    _saved_by_events(st, rid, ids, [("helper", 10, "write_file", "f.md", "failed", "budget", "Saving calls used up", 900.0),
                                    ("lead", 2, "write_file", "f.md", "succeeded", "", "Wrote f.md", 100.0)])
    written, missed, owner = _read(st, rid)
    assert written == ["f.md"], written
    assert missed == [], missed                       # the lead's later save is the last word on the file
    assert owner == {"f.md": ids["lead"]}


def test_the_lead_saves_at_its_step_2_and_the_helper_fails_later_at_its_step_10(w2):  # noqa: F811
    st = w2.st
    rid, ids = _run_with_agents(st)
    _saved_by_events(st, rid, ids, [("lead", 2, "write_file", "f.md", "succeeded", "", "Wrote f.md", 900.0),
                                    ("helper", 10, "write_file", "f.md", "failed", "budget", "Saving calls used up", 100.0)])
    written, missed, owner = _read(st, rid)
    assert written == ["f.md"], written
    assert len(missed) == 1 and missed[0].startswith("f.md: failed (Saving calls used up"), missed
    assert owner == {"f.md": ids["lead"]}             # a failed save takes no ownership


def test_a_restart_keeps_the_event_order(w2):  # noqa: F811
    st = w2.st
    rid, ids = _run_with_agents(st)
    _saved_by_events(st, rid, ids, [("helper", 10, "write_file", "f.md", "failed", "budget", "Saving calls used up", 5.0),
                                    ("lead", 2, "write_file", "f.md", "succeeded", "", "Wrote f.md", 1.0)])
    w2.crash()                                        # a new process reads the same rows
    w2.start()
    written, missed, owner = _read(w2.st, rid)
    assert written == ["f.md"] and missed == [] and owner == {"f.md": ids["lead"]}


def test_a_delete_by_another_agent_then_a_new_write_follow_the_event_order(w2):  # noqa: F811
    st = w2.st
    rid, ids = _run_with_agents(st)
    _saved_by_events(st, rid, ids, [("lead", 1, "write_file", "f.md", "succeeded", "", "Wrote f.md", 1.0),
                                    ("sibling", 1, "delete_file", "f.md", "succeeded", "", "Deleted f.md", 2.0)])
    written, missed, owner = _read(st, rid)
    assert written == [] and owner == {"f.md": None} and missed == []
    _saved_by_events(st, rid, ids, [("helper", 2, "write_file", "f.md", "succeeded", "", "Wrote f.md", 3.0)])
    written, missed, owner = _read(st, rid)
    assert written == ["f.md"] and owner == {"f.md": ids["helper"]}


def test_a_denied_and_an_expired_save_are_listed_with_their_reasons(w2):  # noqa: F811
    st = w2.st
    rid, ids = _run_with_agents(st)
    _saved_by_events(st, rid, ids, [
        ("helper", 3, "write_file", "f.md", "denied", "", "Nobody approved this action within 30 minutes", 1.0),
        ("lead", 4, "write_file", "g.md", "denied", "", "Denied by the person", 2.0)])
    written, missed, owner = _read(st, rid)
    assert written == [] and owner == {"f.md": None}
    assert sorted(missed) == ["f.md: denied (Nobody approved this action within 30 minutes)", "g.md: denied (Denied by the person)"]


def test_calls_saved_before_the_upgrade_come_first_in_finish_order_then_step(w2):  # noqa: F811
    st = w2.st
    rid, ids = _run_with_agents(st)
    with st.db.session(write=True) as s:                  # no events for these calls: the legacy rows
        _call(st, s, rid, ids["helper"], 10, "write_file", "f.md", "succeeded", finished=3.0, summary="Wrote f.md")
        _call(st, s, rid, ids["lead"], 2, "write_file", "f.md", "succeeded", finished=5.0, summary="Wrote f.md")
    written, missed, owner = _read(st, rid)
    assert owner == {"f.md": ids["lead"]}                 # the lead's save finished later, though its step is smaller


def test_a_run_where_each_file_has_one_agent_never_reads_an_event(w2):  # noqa: F811
    st = w2.st
    rid, ids = _run_with_agents(st)
    with st.db.session(write=True) as s:
        _call(st, s, rid, ids["helper"], 1, "write_file", "h.md", "succeeded", finished=1.0, summary="Wrote h.md")
        _call(st, s, rid, ids["lead"], 1, "write_file", "l.md", "failed", finished=2.0, summary="nope")
        for aid in ids.values():                          # events with payloads that cannot be decrypted
            s.add(WkEvent(run_id=rid, agent_id=aid, type="tool_result", payload_enc="not-an-encrypted-payload"))
        s.flush()
    # any attempt to decrypt an event fails here: the payloads above cannot be decrypted
    with st.db.session() as s:
        run = s.get(WkRun, rid)
        assert runs.written_files(st, s, run) == ["h.md"]
        assert runs.not_saved(st, s, run) == ["l.md: failed (nope)"]
        assert runs.file_owner(st, s, run, "h.md") == ids["helper"]


# ---- what an agent's answer lists (0.22.9, round 5): the files that still exist, by every agent's calls -------------------
def _names_for(st, rid, ids, agent):
    from semechka.work import runner
    from types import SimpleNamespace
    with st.db.session() as s:
        a = s.get(WkAgent, ids[agent])
        return runner.AgentRunner._saved_line(SimpleNamespace(st=st), s, a)


def test_a_file_the_same_agent_deleted_is_not_listed_for_it(w2):  # noqa: F811
    st = w2.st
    rid, ids = _run_with_agents(st)
    _saved_by_events(st, rid, ids, [("helper", 1, "write_file", "f.md", "succeeded", "", "Wrote f.md", 1.0),
                                    ("helper", 2, "delete_file", "f.md", "succeeded", "", "Deleted f.md", 2.0)])
    with st.db.session() as s:
        assert runs.written_files(st, s, s.get(WkRun, rid), ids["helper"]) == []
    assert "f.md" not in _names_for(st, rid, ids, "helper")


def test_a_file_another_agent_deleted_is_not_listed_for_the_writer(w2):  # noqa: F811
    st = w2.st
    rid, ids = _run_with_agents(st)
    _saved_by_events(st, rid, ids, [("helper", 1, "write_file", "f.md", "succeeded", "", "Wrote f.md", 1.0),
                                    ("sibling", 1, "delete_file", "f.md", "succeeded", "", "Deleted f.md", 2.0)])
    with st.db.session() as s:
        run = s.get(WkRun, rid)
        assert runs.written_files(st, s, run, ids["helper"]) == []      # the file no longer exists
        assert runs.written_files(st, s, run) == []
    assert "f.md" not in _names_for(st, rid, ids, "helper")


def test_a_file_deleted_and_written_again_is_listed_for_the_new_writer_only(w2):  # noqa: F811
    st = w2.st
    rid, ids = _run_with_agents(st)
    _saved_by_events(st, rid, ids, [("helper", 1, "write_file", "f.md", "succeeded", "", "Wrote f.md", 1.0),
                                    ("sibling", 1, "delete_file", "f.md", "succeeded", "", "Deleted f.md", 2.0),
                                    ("lead", 1, "write_file", "f.md", "succeeded", "", "Wrote f.md", 3.0)])
    with st.db.session() as s:
        run = s.get(WkRun, rid)
        assert runs.written_files(st, s, run) == ["f.md"]
        assert runs.written_files(st, s, run, ids["lead"]) == ["f.md"]
        assert runs.written_files(st, s, run, ids["helper"]) == []
    assert "f.md" in _names_for(st, rid, ids, "lead")
    assert "f.md" not in _names_for(st, rid, ids, "helper")
