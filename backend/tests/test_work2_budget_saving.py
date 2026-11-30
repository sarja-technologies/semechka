"""Work 0.22.9: budgets end with saving, not with lost work.

An agent whose budget is used up gets saving turns (write_file, edit_file, finish only) on the calls and tokens kept back for
them, then one tool-less answer turn. The final answer keeps its token reserve even when prompts are large; a helper gets an
equal share of what the run has left; a helper is not started once the run is closing; a long file is written in parts.
Fast tests on the scripted model (tests/work2_fakes.py); no real model, no host."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

from sqlalchemy import select

from semechka.work import journal, runs
from semechka.work.models import WorkConversation

from .work2_fakes import Reply, call, calls, last_user, say, tool_results, wait_until, w2  # noqa: F401  (w2 is a fixture)

SAVING = {"write_file", "edit_file", "finish"}


def _names(tools) -> set[str]:
    return {t["function"]["name"] for t in (tools or [])}


def _prompt_usage(m) -> tuple[int, int]:
    """Prompt tokens as the messages weigh them (about 3 characters a token), so the reservations are tested against real sizes."""
    return (len(json.dumps(m)) // 3, 40)


def _workspace(w, cid) -> str:
    return w.db(lambda s: s.get(WorkConversation, cid).workspace_id)


def _saving_turns(w, rid_tag="lead"):
    return [e for e in w.model.calls_for(rid_tag) if "You can still save" in last_user(e["messages"])]


# ---- the saving turn --------------------------------------------------------------------------------------------------------
def test_an_agent_out_of_budget_saves_its_file_in_a_saving_turn_and_reports_back(w2):
    cid = w2.conversation(mode="full", limits={"tokens": 60000})

    def lead(turn, m, tools):
        if "You can still save" in last_user(m):
            assert _names(tools) <= SAVING and "write_file" in _names(tools), sorted(_names(tools))
            if not any(r.startswith("Wrote findings/part1.md") for r in tool_results(m)):
                return Reply(calls=[("write_file", {"path": "findings/part1.md", "content": "Part one of the findings.\n"})],
                             usage=(1000, 50))
            return say("Saved part one; the rest was not started.", usage=(1000, 50))
        if turn == 0:
            return Reply(calls=[("plan_get", {})], usage=(25000, 50))
        return Reply(calls=[("list_files", {"depth": 1})], usage=(25000, 50))
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] a long job", strategy="single_agent")["run_id"]
    assert w2.wait_run(rid)["status"] == "partial_success"
    saved = w2.exec.files[_workspace(w2, cid)]["findings/part1.md"]
    assert saved == b"Part one of the findings.\n"
    answer = w2.messages(cid)[-1]
    assert answer == ("assistant", "Saved part one; the rest was not started.\n\nFiles saved in the workspace: findings/part1.md.")
    assert len(_saving_turns(w2)) >= 1


# ---- the final answer keeps its reserve --------------------------------------------------------------------------------------
def test_the_final_answer_still_gets_a_turn_when_the_prompts_are_large(w2):
    cid = w2.conversation(mode="full", limits={"tokens": 60000})
    body = "x" * 12000     # each reply writes a part: the prompt grows by about 4000 tokens a turn

    def lead(turn, m, tools):
        if "You can still save" in last_user(m) or "budget for this work is used up" in last_user(m):
            return say("Partial: the parts saved so far are what there is.", usage=_prompt_usage(m))
        if turn < 4:
            return Reply(calls=[("write_file", {"path": f"parts/p{turn}.md", "content": body})], usage=_prompt_usage(m))
        return Reply(calls=[("list_files", {})], usage=_prompt_usage(m))
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] many parts", strategy="single_agent")["run_id"]
    run = w2.wait_run(rid)
    assert run["status"] == "partial_success"
    answer = w2.messages(cid)[-1][1]
    assert answer.startswith("Partial: the parts saved so far are what there is.")
    assert answer.endswith("Files saved in the workspace: parts/p0.md, parts/p1.md, parts/p2.md, parts/p3.md.")
    assert run["counters"]["tokens_in"] + run["counters"]["tokens_out"] <= 60000 + 4096 + 2000


# ---- a helper's share ----------------------------------------------------------------------------------------------------------
# (0.22.9: replaced by test_work2_shares.py)


# (0.22.9: replaced by test_work2_clock.py and test_work2_stages.py)


# ---- closing and the deadline -------------------------------------------------------------------------------------------------
# (0.22.9: replaced by test_work2_clock.py and test_work2_stages.py)


# ---- files in parts (0.22.9: numbered part files; append=true is gone) ---------------------------------------------------------
def test_a_long_result_is_saved_as_numbered_part_files_that_are_not_joined(w2):
    cid = w2.conversation(mode="full")
    w2.model.script("lead", lambda t, m, tools: [
        call("write_file", path="findings/heat-pump-costs-01.md", content="# Heat pump costs\nPart one.\n"),
        call("write_file", path="findings/heat-pump-costs-02.md", content="Part two.\n"),
        say("Saved in two parts: heat-pump-costs-01.md and heat-pump-costs-02.md; they are not joined."),
    ][min(t, 2)])
    rid = w2.send(cid, "[[lead]] write it in parts", strategy="single_agent")["run_id"]
    assert w2.wait_run(rid)["status"] == "succeeded"
    files = w2.exec.files[_workspace(w2, cid)]
    assert files["findings/heat-pump-costs-01.md"] == b"# Heat pump costs\nPart one.\n"
    assert files["findings/heat-pump-costs-02.md"] == b"Part two.\n"


def test_append_is_gone_from_the_tool_schema_and_the_code(w2):
    cid = w2.conversation(mode="full")
    seen = {}

    def lead(turn, m, tools):
        seen.setdefault("write", [x for x in (tools or []) if x["function"]["name"] == "write_file"])
        return say("ok")
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] anything", strategy="single_agent")["run_id"]
    assert w2.wait_run(rid)["status"] == "succeeded"
    (write_spec,) = seen["write"]
    assert set(write_spec["function"]["parameters"]["properties"]) == {"path", "content"}
    from semechka.work.tools import core
    assert not hasattr(core, "APPEND_MAX_BYTES")


def test_the_lead_replaces_a_helper_file_only_after_the_helper_task_ends(w2):
    cid = w2.conversation(mode="full")
    seen = {}

    def helper(turn, m, tools):
        if turn == 0:
            return call("write_file", path="findings/topic-01.md", content="helper text\n")
        seen.setdefault("helper", tool_results(m))
        return say("saved")

    def lead(turn, m, tools):
        if turn == 3:
            seen.setdefault("lead", tool_results(m))
            return say("done")
        return [calls(("spawn_agent", {"title": "Helper", "brief": "[[helper]] save the topic"})),
                call("wait_for"),
                call("write_file", path="findings/topic-01.md", content="lead text\n")][turn]
    w2.model.script("helper", helper)
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] split the work")["run_id"]
    w2.wait_run(rid)
    text = w2.exec.files[_workspace(w2, cid)]["findings/topic-01.md"]
    # 0.22.9: the helper's task has ended by the time the lead (above it) writes, so the lead may replace the file. While the
    # helper's task was open, a write by another task would have been refused (test_work2_file_owner.py).
    assert text == b"lead text\n"
    refused = [r for r in seen.get("helper", []) + seen.get("lead", []) if "saved by another agent" in r]
    assert refused == [], seen


# ---- what the listing says is saved (0.22.9; the rows are faked, so each rule is tested on its own) --------------------------
class _Row(SimpleNamespace):
    pass


def _rows(*items):
    """(tool, path, status, summary, agent) rows in the order they were called."""
    return [_Row(tool=t, status=st, result_summary=sm, agent_id=ag, step_n=i, idx=0, args_enc=None, error="")
            for i, (t, path, st, sm, ag) in enumerate(items)], [p for (_, p, _, _, _) in items]


def _fake_saves(monkeypatch, items):
    rows, paths = _rows(*items)

    def fake(st, s, run, agent_id=None, *, status=None):
        for r, p in zip(rows, paths):
            if agent_id and r.agent_id != agent_id:
                continue
            if status and r.status != status:
                continue
            if not status and r.status not in ("succeeded", "failed", "denied"):
                continue
            yield r, p
    monkeypatch.setattr(runs, "_save_calls", fake)


RUN = SimpleNamespace(id="r", org_id="o")


def test_the_listing_leaves_out_a_file_removed_by_a_later_delete(monkeypatch):
    _fake_saves(monkeypatch, [
        ("write_file", "a.md", "succeeded", "", "L"),
        ("write_file", "b.md", "succeeded", "", "L"),
        ("delete_file", "a.md", "succeeded", "", "L"),
        ("write_file", "c.md", "failed", "disk full", "L"),
    ])
    assert runs.written_files(None, None, RUN) == ["b.md"]
    _fake_saves(monkeypatch, [("write_file", "a.md", "succeeded", "", "L"), ("delete_file", "a.md", "succeeded", "", "L"),
                              ("write_file", "a.md", "succeeded", "", "L")])
    assert runs.written_files(None, None, RUN) == ["a.md"]      # written again after the delete: listed again


def test_a_denied_or_failed_save_is_listed_as_not_saved_with_its_reason(monkeypatch):
    _fake_saves(monkeypatch, [
        ("write_file", "findings/topic-02.md", "denied", "Nobody approved this action within 30 minutes", "L"),
        ("edit_file", "findings/topic-01.md", "failed", "old text not found", "L"),      # an argument error: not listed (0.22.9)
        ("edit_file", "findings/topic-04.md", "denied", "Nobody approved this action within 30 minutes", "L"),
        ("delete_file", "findings/topic-05.md", "failed", "There is no file", "L"),      # a delete is never listed (0.22.9)
        ("write_file", "findings/topic-03.md", "succeeded", "", "L"),
    ])
    missed = runs.not_saved(None, None, RUN)
    assert missed == ["findings/topic-02.md: denied (Nobody approved this action within 30 minutes)",
                      "findings/topic-04.md: denied (Nobody approved this action within 30 minutes)"]
    assert runs.written_files(None, None, RUN) == ["findings/topic-03.md"]   # a denied save is never listed as saved


def test_a_file_is_owned_by_the_agent_that_saved_it_last(monkeypatch):
    _fake_saves(monkeypatch, [("write_file", "x.md", "succeeded", "", "A"), ("write_file", "x.md", "failed", "", "B")])
    assert runs.file_owner(None, None, RUN, "x.md") == "A"        # a failed save takes nothing
    _fake_saves(monkeypatch, [("write_file", "x.md", "succeeded", "", "A"), ("delete_file", "x.md", "succeeded", "", "A")])
    assert runs.file_owner(None, None, RUN, "x.md") is None


# ---- stop and restart during the saving turns ------------------------------------------------------------------------------------
def test_stop_during_a_saving_turn_ends_the_run_at_once(w2):
    cid = w2.conversation(mode="full", limits={"tool_calls": 2})

    def lead(turn, m, tools):
        if "You can still save" in last_user(m):
            return Reply(text="never", delay=30)
        return call("list_files", depth=turn + 1)
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] look around", strategy="single_agent")["run_id"]
    wait_until(lambda: _saving_turns(w2), what="a saving turn")
    t0 = time.monotonic()
    r = w2.api.post(f"/api/work/v2/runs/{rid}/cancel")
    assert r.status_code == 200
    run = w2.wait_run(rid, timeout=15)
    assert run["status"] == "cancelled" and time.monotonic() - t0 < 10


def _calls_and_counter(w2, rid):
    """(succeeded calls by tool, the run's tool-call counter) read from the database."""
    from sqlalchemy import select as _sel
    from semechka.work.models import WkRun as _R, WkToolCall as _TC

    def q(s):
        rows = list(s.execute(_sel(_TC).where(_TC.run_id == rid)).scalars())
        ok = {}
        for c in rows:
            if c.status == "succeeded":
                ok[c.tool] = ok.get(c.tool, 0) + 1
        return ok, s.get(_R, rid).used_tool_calls
    return w2.db(q)


def test_a_restart_during_a_saving_turn_does_not_add_saving_turns(w2):
    # 0.22.9 (coordinator decision): limit 4 keeps one call back (acap // 4 = 1): three ordinary calls, then one save.
    # The limit of 2 keeps nothing back, which is correct for 0.22.6-style tiny limits, so it is not used here.
    cid = w2.conversation(mode="full", limits={"tool_calls": 4})

    def lead(turn, m, tools):
        if "You can still save" in last_user(m):          # the saving note also says the budget is used up: check it first
            if len(_saving_turns(w2)) >= 2:               # the second saving turn: interrupted by the restart
                return Reply(text="never", delay=30)
            return Reply(calls=[("write_file", {"path": "notes/a.md", "content": "First saving turn.\n"})])
        if "budget for this work is used up" in last_user(m):
            return say("Wrapped up after the restart.")
        return call("list_files", depth=1)
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] look around", strategy="single_agent")["run_id"]
    wait_until(lambda: len(_saving_turns(w2)) >= 2, what="second saving turn")
    ok, counter = _calls_and_counter(w2, rid)
    assert ok.get("list_files") == 3 and ok.get("write_file") == 1, ok   # three ordinary calls, one save, before the restart
    assert counter == 4, counter                                          # never higher than the limit
    w2.stop()
    w2.start()
    run = w2.wait_run(rid)
    assert run["status"] == "partial_success"
    ok, counter = _calls_and_counter(w2, rid)
    assert ok.get("list_files") == 3 and ok.get("write_file") == 1, ok   # the restart added no call
    assert counter == 4, counter                                          # and the counter did not go higher
    answer = w2.messages(cid)[-1]
    assert answer[0] == "assistant" and answer[1].startswith("Wrapped up after the restart.")
    assert "Files saved in the workspace: notes/a.md." in answer[1]   # only the file whose write succeeded
    assert len(_saving_turns(w2)) == 2                # the restart resumed at the answer: no third saving turn
    assert w2.exec.files[_workspace(w2, cid)]["notes/a.md"] == b"First saving turn.\n"


# ---- 0.22.9 (revised): "Not saved" matching and the status rule (pure) ---------------------------------------------------------
def test_a_later_successful_save_of_the_same_full_path_takes_it_out_of_not_saved(monkeypatch):
    _fake_saves(monkeypatch, [
        ("write_file", "findings/a.md", "denied", "Denied by the person", "L"),
        ("write_file", "findings/a.md", "succeeded", "", "L"),
    ])
    assert runs.not_saved(None, None, RUN) == []
    assert runs.written_files(None, None, RUN) == ["findings/a.md"]


def test_the_same_file_name_in_another_folder_is_a_different_file(monkeypatch):
    _fake_saves(monkeypatch, [
        ("write_file", "findings/a.md", "denied", "Denied by the person", "L"),
        ("write_file", "other/a.md", "succeeded", "", "L"),
    ])
    assert runs.not_saved(None, None, RUN) == ["findings/a.md: denied (Denied by the person)"]
    assert runs.written_files(None, None, RUN) == ["other/a.md"]


def test_spellings_of_one_path_are_one_file():
    assert runs.canon_path("/work/findings//a.md") == runs.canon_path("findings/./a.md") == "findings/a.md"
    assert runs.canon_path("findings\\a.md") == "findings/a.md"
    assert runs.canon_path("findings/a.md") != runs.canon_path("other/a.md")


def test_an_agent_cannot_delete_a_file_another_agent_saved(w2):
    cid = w2.conversation(mode="full")
    seen = {}

    def helper(turn, m, tools):
        if turn == 0:
            return call("write_file", path="findings/mine-01.md", content="helper text\n")
        return say("saved")

    def lead(turn, m, tools):
        if turn == 3:
            seen["lead"] = tool_results(m)
            return say("done")
        return [calls(("spawn_agent", {"title": "Helper", "brief": "[[helper]] save the topic"})),
                call("wait_for"),
                call("delete_file", path="findings/mine-01.md")][turn]
    w2.model.script("helper", helper)
    w2.model.script("lead", lead)
    rid = w2.send(cid, "[[lead]] split the work")["run_id"]
    w2.wait_run(rid)
    # 0.22.9: the helper has ended, so the lead (above it) may delete its file; before, only the lead's own files were safe
    assert "findings/mine-01.md" not in w2.exec.files[_workspace(w2, cid)]
    assert not any("saved by another agent" in r for r in seen.get("lead", []))
