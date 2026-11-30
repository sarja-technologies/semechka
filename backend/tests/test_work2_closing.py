"""Work 0.22.9, review round 2 (A1): closing stops ordinary work, parents with live helpers wait without a model turn, and no
helper starts once the run is closing. Real supervisor and runners; the test moves a fake clock (see test_work2_stages.py)."""
from __future__ import annotations

import time

from semechka.work import journal
from semechka.work.models import WkRun

from .test_work2_stages import LIMITS, _agent, _run, clk  # noqa: F401  (clk is a fixture)
from .work2_fakes import Reply, call, last_user, say, tool_results, wait_until, w2  # noqa: F401  (w2 is a fixture)

ANSWER_MARKERS = ("this run is closing", "budget for this work is used up", "You can still save", "have finished or stopped")


def _is_answer_turn(m) -> bool:
    txt = last_user(m)
    return any(k in txt for k in ANSWER_MARKERS)


def _set_closing(w, rid, at: float, reason: str) -> None:
    with w.st.db.session(write=True) as s:          # the app's write gate (w.db has none: "database is locked" when busy)
        r = s.get(WkRun, rid)
        r.budget = {**(r.budget or {}), "closing_at": at, "closing_reason": reason}


def test_closing_by_tokens_stops_ordinary_turns_and_the_lead_waits_for_its_helper(w2, clk):  # noqa: F811
    cid = w2.conversation(mode="full", limits=LIMITS)
    HOLD = 8.0      # each agent's later calls take this long, so closing starts while both are in one (no turn can slip in)

    def lead(turn, m, tools):
        if _is_answer_turn(m):
            return say("ANSWER after the helper ended.")
        if turn == 0:
            return call("spawn_agent", title="Dig", brief="[[helper]] keep digging", role="research", key="helper")
        return Reply(calls=[("list_files", {"depth": turn % 3 + 1})], delay=HOLD if turn >= 2 else 0.1)

    def helper(turn, m, tools):
        if _is_answer_turn(m):
            return say("helper saved and stopped.")
        return Reply(calls=[("list_files", {"depth": turn % 3 + 1})], delay=HOLD if turn >= 1 else 0.1)
    w2.model.script("lead", lead)
    w2.model.script("helper", helper)
    rid = w2.send(cid, "[[lead]] dig")["run_id"]

    def in_call(tag: str, first_long: int) -> bool:              # in a long call that has at least half its time left
        c = w2.model.calls_for(tag)
        return bool(c) and c[-1]["turn"] >= first_long and c[-1]["end"] is None and time.time() - c[-1]["start"] < HOLD / 2
    wait_until(lambda: in_call("lead", 2) and in_call("helper", 1), 60, what="both agents in a long call")
    before = len(w2.model.calls_for("lead")), len(w2.model.calls_for("helper"))
    _set_closing(w2, rid, 100.0, "tokens")
    clk.t += 100.0
    assert len(w2.model.calls_for("lead")) == before[0] and len(w2.model.calls_for("helper")) == before[1]
    wait_until(lambda: w2.model.calls_for("lead")[before[0] - 1]["end"] and w2.model.calls_for("helper")[before[1] - 1]["end"],
               30, what="both calls ended")
    time.sleep(3)                                                # the supervisor ticks several times while closing
    after = w2.model.calls_for("lead")[before[0]:], w2.model.calls_for("helper")[before[1]:]
    # no ordinary turn after closing starts: every new call is an answer or a saving turn
    assert all(_is_answer_turn(e["messages"]) for e in after[0] + after[1]), "an ordinary turn ran after closing"
    clk.t += 200.0                                               # the helper's own stage starts and ends
    run = w2.wait_run(rid, timeout=40)
    assert run["status"] in ("succeeded", "partial_success")
    lead_answers = [e for e in w2.model.calls_for("lead") if _is_answer_turn(e["messages"])]
    assert len(lead_answers) == 1, "the lead answers exactly once"
    # the lead's answer came after its helper ended: its prompt carries the helper's result
    assert "have finished or stopped" in last_user(lead_answers[0]["messages"]) or any(
        "have finished or stopped" in str(m.get("content")) for m in lead_answers[0]["messages"])


def test_time_closing_starts_no_helper_after_the_block_start(w2, clk):  # noqa: F811
    cid = w2.conversation(mode="full", limits=LIMITS)
    plan = journal.finish_plan(type("R", (), {"started_at": 1.0, "budget": {"wall_s": LIMITS["wall_s"], "depth": 2}})())
    seen = {}

    def lead(turn, m, tools):
        if turn == 0:
            clk.t += plan["block_start"] + 1.0                   # the run is now past its block start (run clock)
            return call("spawn_agent", title="Late", brief="[[helper]] too late", role="research", key="late")
        if turn == 1:
            seen["results"] = tool_results(m)                    # the refusal of the spawn
            return say("done without helpers")
        return say("done without helpers")
    w2.model.script("lead", lead)
    w2.model.script("helper", lambda t, m, tools: say("should never run"))
    rid = w2.send(cid, "[[lead]] try to add a helper")["run_id"]
    w2.wait_run(rid, timeout=30)
    assert w2.model.calls_for("helper") == []                    # no helper started after the block start
    assert any("no new agent can start" in r for r in seen.get("results", []))
    assert not _is_answer_turn(w2.model.calls_for("lead")[0]["messages"])   # its first turn was an ordinary one


def test_a_lead_alone_with_60000_tokens_is_not_closing_at_its_first_turn(w2):  # noqa: F811
    """Regression guard for this round's change: closing by tokens used to count a helper's share (60 000) even for a run with
    no helpers, so a 60 000-token lead was closing before its first turn and saw only the saving prompt."""
    cid = w2.conversation(mode="full", limits={"tokens": 60000})

    def lead(turn, m, tools):
        if turn == 0:
            assert "budget for this work is used up" not in last_user(m) and "You can still save" not in last_user(m)
            return call("list_files", depth=1)
        return say("done")
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] one listing")["run_id"]
    run = w2.wait_run(rid)
    assert run["status"] == "succeeded", run["status"]           # an error in the script above ends the run as failed
    sent = w2.model.calls_for("lead")
    assert len(sent) == 2 and all("list_files" in e["tools"] for e in sent), [e["tools"] for e in sent]   # two ordinary turns
