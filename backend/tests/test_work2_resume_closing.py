"""Work 0.22.9, review round 2 (R1): a helper that has started is claimed again during closing, in a time close and in a
tool-call close, after (a) an approval is decided, (b) its child finishes and wakes it, (c) a restart. Each helper must be
claimed again and save its file, its parent must be woken once, and the lead must use the result. In the time close, the helper
directly under the lead also does a normal turn between 4 800 s and 5 550 s (fake clock)."""
from __future__ import annotations

import time

import pytest
from sqlalchemy import select

from semechka.work import journal
from semechka.work.models import WkRun

from .test_work2_stages import T0, _agent, _run, clk  # noqa: F401  (clk is a fixture)
from .work2_fakes import Reply, call, calls, last_user, say, tool_results, wait_until, w2  # noqa: F401  (w2 is a fixture)
from .test_work2_engine import lead_of, workspace

BLOCK = 4800.0          # the time close: the block start of a 7 200 s run
TOOL_CAP = 60           # the tool-call close: the run's closing threshold (60 - 3 kept back) is reached by the lead's calls


def _limits(kind: str, **more) -> dict:
    base = {"wall_s": 7200, "approval_timeout_s": 100000, "agent_steps": 200}
    if kind == "tools":
        base["tool_calls"] = TOOL_CAP
    base.update(more)
    return base


def _closing(w, rid, kind: str, clk) -> None:
    """Close the run: by the clock (time), or by the tool-call closing the engine sets when the run's used calls reach the
    threshold (tools). The threshold count itself is tested in test_work2_tool_reserves.py; here the closing fields are set the
    same way the engine sets them, because a helper's own limit ends its calls before the run's threshold is reached."""
    if kind == "time":
        clk.t = T0 + BLOCK + 1.0
        return

    with w.st.db.session(write=True) as s:
        run = s.get(WkRun, rid)
        run.budget = {**(run.budget or {}), "closing_at": journal.run_clock(run), "closing_reason": "tool calls"}


def _said(m) -> str:
    """Every message text the model was sent (user text and tool results)."""
    return " ".join(str(x.get("content") or "") for x in m)


def _helper(w, rid):
    lead = lead_of(w, rid)
    return next(a for a in w.agents(rid) if a.parent_agent_id == lead.id)


def _lead_script(w, kind: str, key: str, clk, *, wait: bool):
    def lead(turn, m, tools):
        txt = _said(m)
        if "H-RESULT" in txt:
            return say("LEAD FINAL " + "used H-RESULT")
        if turn == 0:
            return call("spawn_agent", title="Dig", brief=f"[[{key}]] dig", role="research", key="helper")
        if wait:                          # the lead waits for its helper (no calls of its own drive the close)
            return call("wait_for", timeout_s=100000)
        return calls(*[("list_files", {"depth": turn * 10 + i}) for i in range(4)])
    return lead


def _check_saved(w, cid, path: str, text: str) -> None:
    assert w.exec.files.get(workspace(w, cid), {}).get(path) == text.encode(), f"{path} not saved"


# ---- (a) an approval decided after closing starts ------------------------------------------------------------------------------
@pytest.mark.parametrize("kind", ["time", "tools"])
def test_an_approval_decided_after_closing_starts_wakes_the_helper_to_save(w2, clk, kind):  # noqa: F811
    cid = w2.conversation(mode="ask", limits=_limits(kind))
    seen = {}

    def helper(turn, m, tools):
        if turn == 0:
            return call("write_file", path="h/out.md", content="H-RESULT-A")
        seen.setdefault("after", []).append(clk.t)
        return say("H-RESULT-A saved.")
    w2.model.script("lead", _lead_script(w2, kind, "helper", clk, wait=(kind == "time")))
    w2.model.script("helper", helper)
    rid = w2.send(cid, "[[lead]] write the part")["run_id"]
    appr = wait_until(lambda: w2.run(rid)["approvals"], what="the helper's approval")[0]
    if kind == "time":
        clk.t = T0 + BLOCK + 1.0                                 # the closing block starts while the approval waits
    else:
        _closing(w2, rid, kind, clk)
    time.sleep(1)
    r = w2.api.post(f"/api/work/v2/tool_calls/{appr['id']}/decision", json={"decision": "approve"})
    assert r.status_code == 200, r.text
    run = w2.wait_run(rid, timeout=90)
    _check_saved(w2, cid, "h/out.md", "H-RESULT-A")
    assert "after" in seen, "the helper was never claimed again after its approval"
    if kind == "time":
        assert all(BLOCK <= t - T0 < 5550 for t in seen["after"]), seen["after"]   # a normal turn between 4 800 and 5 550 s
    assert "LEAD FINAL used H-RESULT" in w2.messages(cid)[-1][1]
    assert run["status"] in ("succeeded", "partial_success")


# ---- (b) a parent woken after its child finishes ---------------------------------------------------------------------------------
@pytest.mark.parametrize("kind", ["time", "tools"])
def test_a_helper_woken_after_its_child_finishes_during_closing_is_claimed_and_uses_the_result(w2, clk, kind):  # noqa: F811
    cid = w2.conversation(mode="full", limits=_limits(kind))
    seen = {"wake": [], "grand_saved": False}

    def helper(turn, m, tools):
        txt = _said(m)
        if "G-RESULT" in txt:                                     # woken by its child: its one wake-up turn
            seen["wake"].append(clk.t)
            return say("H-RESULT using G-RESULT")
        if turn == 0:
            return call("spawn_agent", title="Grand", brief="[[grand]] check", role="research", key="grand")
        return call("wait_for", timeout_s=100000)

    def grand(turn, m, tools):
        last = last_user(m)
        if "You can still save" in last and not seen.get("g_wrote"):
            seen["g_wrote"] = True
            return call("write_file", path="g/out.md", content="G-RESULT")
        if seen.get("g_wrote") or "budget for this work is used up" in last:
            return say("G-RESULT")
        return calls(*[("list_files", {"depth": turn * 10 + i}) for i in range(2)])
    w2.model.script("lead", _lead_script(w2, kind, "helper", clk, wait=True))
    w2.model.script("helper", helper)
    w2.model.script("grand", grand)
    rid = w2.send(cid, "[[lead]] check it")["run_id"]
    wait_until(lambda: any(a.parent_agent_id is not None and a.status == "waiting_children" for a in w2.agents(rid)),
               60, what="the helper waits for its child")
    # the grandchild must have STARTED before closing (a child that never started cannot start during closing)
    wait_until(lambda: any(a.depth == 2 and a.status == "running" for a in w2.agents(rid)), 60, what="the grandchild running")
    if kind == "time":
        clk.t = T0 + BLOCK + 1.0                                  # the grandchild's stage starts: it saves and finishes
    else:
        _closing(w2, rid, kind, clk)
    run = w2.wait_run(rid, timeout=120)
    _check_saved(w2, cid, "g/out.md", "G-RESULT")
    assert len(seen["wake"]) == 1, f"the helper was woken {len(seen['wake'])} times"     # the parent is woken once
    assert "LEAD FINAL used H-RESULT" in w2.messages(cid)[-1][1]
    assert run["status"] in ("succeeded", "partial_success")


# ---- (c) a restart during closing ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("kind", ["time", "tools"])
def test_a_helper_interrupted_by_a_restart_during_closing_is_claimed_again_and_saves(w2, clk, kind):  # noqa: F811
    cid = w2.conversation(mode="full", limits=_limits(kind))
    seen = {"after_restart": []}
    state = {"crashed": False}

    def helper(turn, m, tools):
        if not state["crashed"]:
            time.sleep(0)
            return Reply(calls=[("list_files", {"depth": 1})], delay=3.0)     # live when the restart comes
        seen["after_restart"].append(clk.t)
        if not state.get("wrote"):                              # one save, then the answer (a saving phase has two turns)
            state["wrote"] = True
            return call("write_file", path="h/out.md", content="H-RESULT-C")
        return say("H-RESULT-C saved.")
    w2.model.script("lead", _lead_script(w2, kind, "helper", clk, wait=(kind == "time")))
    w2.model.script("helper", helper)
    rid = w2.send(cid, "[[lead]] keep going")["run_id"]
    wait_until(lambda: any(a.parent_agent_id is not None and a.status == "running" for a in w2.agents(rid)), 60,
               what="the helper running")
    if kind == "time":
        clk.t = T0 + BLOCK + 1.0
    else:
        _closing(w2, rid, kind, clk)
    state["crashed"] = True
    w2.crash()
    w2.start()
    run = w2.wait_run(rid, timeout=120)
    _check_saved(w2, cid, "h/out.md", "H-RESULT-C")
    assert seen["after_restart"], "the helper was not claimed again after the restart"
    if kind == "time":
        assert all(BLOCK <= t - T0 < 5550 for t in seen["after_restart"]), seen["after_restart"]
    assert "LEAD FINAL used H-RESULT" in w2.messages(cid)[-1][1]
    assert run["status"] in ("succeeded", "partial_success")
