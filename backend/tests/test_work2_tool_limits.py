"""Work 0.22.9 (coordinator, decision on tiny tool-call limits): limits 1, 2 and 3 keep nothing back for saving (acap // 4 = 0).
The run never goes over its limit, ends by itself, keeps the work already saved, lists refused saves under "Not saved" with the
reason, and never lists a file that was not written. Honesty check: the wrap-up prompt names the tool-call limit as the reason."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from semechka.work.models import WkRun, WkToolCall

from .work2_fakes import call, calls, last_user, say, w2  # noqa: F401  (w2 is a fixture)


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_a_tiny_tool_call_limit_is_never_passed_and_the_run_ends_honestly(w2, limit):  # noqa: F811
    """Turn 0 asks for two writes: a workspace file (kept) and a path outside the workspace (refused: a failure of its own at
    limits 2 and 3, or the budget's refusal at limit 1). The refused one must be listed under "Not saved" with its reason.
    Nothing is kept back at these limits, so no saving turn runs (the lead's last model turn is kept for the answer)."""
    cid = w2.conversation(mode="full", limits={"tool_calls": limit})
    seen = {}

    def lead(turn, m, tools):
        txt = last_user(m)
        if turn == 0:
            seen["first"] = txt                                 # the closing fix: a tiny limit must not close before its first call
        if "budget for this work is used up" in txt:
            seen["wrap"] = txt
            return say("Partial: the tool-call limit was reached before the rest was written.")
        if turn == 0:
            return calls(("write_file", {"path": "parts/a.md", "content": "first part"}),
                         ("write_file", {"path": "../b.md", "content": "second part"}))
        return call("list_files", depth=turn)
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] write the parts", strategy="single_agent")["run_id"]
    run = w2.wait_run(rid, timeout=60)                          # the run ends by itself
    assert run["status"] == "partial_success", run["status"]
    assert "budget for this work is used up" not in seen.get("first", ""), seen.get("first")

    def q(s):
        rows = list(s.execute(select(WkToolCall).where(WkToolCall.run_id == rid)).scalars())
        return [(c.tool, c.status, c.args_enc) for c in rows], s.get(WkRun, rid).used_tool_calls
    rows, counter = w2.db(q)
    ok = [t for t, st, *_ in rows if st == "succeeded"]
    assert len(ok) <= limit and counter <= limit, (rows, counter, limit)   # never over the limit
    # the two calls of turn 0 run at the same time: with one call left, whichever takes it decides the outcome. Either the kept
    # file is saved, or it is refused by the budget and listed under "Not saved" (checked below). Never both, never neither.
    assert len(ok) <= limit
    assert "tool calls" in seen.get("wrap", ""), seen.get("wrap")              # the model was told the tool-call limit was the reason
    answer = w2.messages(cid)[-1][1]
    assert answer.startswith("Partial: the tool-call limit was reached")
    if "Files saved in the workspace: parts/a.md." in answer:               # the work already saved is kept
        assert answer.count("parts/a.md") == 1                              # named once: under "Files saved" only
    else:
        assert "Not saved: parts/a.md:" in answer                           # refused by the budget: listed with its reason
    assert "../b.md" not in answer.split("Not saved")[0]                      # a refused file is never listed as saved
    assert "Not saved: ../b.md:" in answer                                    # the refused save is listed with its reason
    reason = answer.split("Not saved: ../b.md:")[1].split("\n")[0].strip()
    assert reason and reason not in ("", "(no reason)")
