"""Work 0.22.9: the finishing stages and the run clock. Pure functions with explicit times (no sleeping, no model).

Every rule is checked with the default limits (7 000 000 tokens, 7 200 s, 750 tool calls) and with the 0.22.6 limits
(2 000 000 tokens, 3 600 s, 300 tool calls); the stage arithmetic depends on the wall time only."""
from types import SimpleNamespace

import pytest

from semechka.work import journal

OLD = {"tokens": 2_000_000, "wall_s": 3600, "tool_calls": 300}
NEW = {"tokens": 7_000_000, "wall_s": 7200, "tool_calls": 750}


def run(wall: int, started: float = 1_000_000.0, depth: int = 2, **extra) -> SimpleNamespace:
    budget = {"wall_s": wall, "depth": depth, **extra}
    return SimpleNamespace(started_at=started, budget=budget, used_tokens_in=0, used_tokens_out=0, used_tool_calls=0)


@pytest.mark.parametrize("limits", [NEW, OLD], ids=["new", "old"])
def test_the_whole_finishing_block_is_at_most_a_third_of_the_wall_time(limits):
    r = run(limits["wall_s"])
    p = journal.finish_plan(r)
    assert p["F"] <= limits["wall_s"] // 3
    assert p["block_end"] == pytest.approx(limits["wall_s"])


def test_default_schedule_numbers():
    p = journal.finish_plan(run(7200))
    assert (p["W"], p["G"], p["D"], p["F"], p["block_start"]) == (900, 750, 2, 2400, 4800)
    assert journal.stage(run(7200), 0) == (6300, 7200)       # the lead's answer stage: the last W seconds
    assert journal.stage(run(7200), 1) == (5550, 6300)       # helpers at depth 1 save before the lead's stage
    assert journal.stage(run(7200), 2) == (4800, 5550)       # deepest helpers save first


@pytest.mark.parametrize("limits", [NEW, OLD], ids=["new", "old"])
def test_stages_are_ordered_deepest_first_and_do_not_overlap(limits):
    r = run(limits["wall_s"])
    spans = [journal.stage(r, d) for d in (2, 1, 0)]
    for (s1, e1), (s2, e2) in zip(spans, spans[1:]):
        assert s1 < e1 and e1 == pytest.approx(s2)        # each stage starts where the one before it ends


def test_a_depth_beyond_the_configured_one_uses_the_deepest_stage():
    r = run(7200, depth=2)
    assert journal.stage(r, 5) == journal.stage(r, 2)


def test_a_run_without_a_wall_budget_has_no_stages(monkeypatch):
    monkeypatch.setattr(journal, "_clock", lambda: 100.0)
    r = SimpleNamespace(started_at=5.0, budget={"tokens": 10}, used_tokens_in=0, used_tokens_out=0)
    assert journal.finish_plan(r) is None and journal.stage(r, 0) is None
    assert journal.run_deadline(r) is None and not journal.closing(r)


@pytest.mark.parametrize("limits", [NEW, OLD], ids=["new", "old"])
def test_closing_by_tokens_or_tool_calls_moves_the_block_earlier_never_later(limits):
    timed = journal.finish_plan(run(limits["wall_s"]))["block_start"]
    early = run(limits["wall_s"], closing_at=timed / 2, closing_reason="tool calls")
    p = journal.finish_plan(early)
    assert p["block_start"] == pytest.approx(timed / 2)
    assert p["block_end"] <= limits["wall_s"]
    late = run(limits["wall_s"], closing_at=limits["wall_s"] - 10)        # later than the timed block: the timed one is used
    assert journal.finish_plan(late)["block_start"] == pytest.approx(timed)


def test_closing_begins_with_the_block_and_never_reopens(monkeypatch):
    r = run(7200)
    monkeypatch.setattr(journal, "_clock", lambda: 1_000_000.0 + 4799)
    assert not journal.closing(r)
    monkeypatch.setattr(journal, "_clock", lambda: 1_000_000.0 + 4800)
    assert journal.closing(r)                       # the time block has begun
    monkeypatch.setattr(journal, "_clock", lambda: 1_000_000.0 + 10)     # the clock going back cannot reopen it
    r.budget["closing_at"] = 10.0                   # a token or tool-call limit started closing (stored in run.budget)
    assert journal.closing(r)


def test_run_clock_counts_all_time_without_a_pause():
    r = run(7200)
    assert journal.run_clock(r, 1_000_000.0 + 123) == pytest.approx(123)


def test_a_paused_run_stops_its_clock_and_resumes_where_it_stopped():
    r = run(7200)
    r.budget["paused_at"] = 1_000_000.0 + 600
    assert journal.run_clock(r, 1_000_000.0 + 600) == pytest.approx(600)
    assert journal.run_clock(r, 1_000_000.0 + 90_000) == pytest.approx(600)        # overnight: still 600
    r.budget = {k: v for k, v in {**r.budget, "paused_s": 90_000 - 600}.items() if k != "paused_at"}   # resumed at 90 000
    assert journal.run_clock(r, 1_000_000.0 + 90_000 + 300) == pytest.approx(900)


def test_pauses_add_up_over_several_pauses():
    r = run(7200, paused_s=500.0)
    assert journal.run_clock(r, 1_000_000.0 + 1000) == pytest.approx(500)
    r.budget["paused_at"] = 1_000_000.0 + 1000
    assert journal.run_clock(r, 1_000_000.0 + 2000) == pytest.approx(500)


def test_old_runs_without_pause_values_count_all_their_time():
    old = SimpleNamespace(started_at=1_000_000.0, budget={"wall_s": 3600, "tokens": 2_000_000}, used_tokens_in=0,
                          used_tokens_out=0)
    assert journal.run_clock(old, 1_000_000.0 + 3000) == pytest.approx(3000)
    assert journal.stage(old, 0)[1] == pytest.approx(3600)


def test_at_run_second_uses_the_clock_time_it_will_be_reached():
    r = run(7200)
    assert journal.at_run_second(r, 6300, 1_000_000.0 + 100) == pytest.approx(1_000_000.0 + 6300)
    r.budget["paused_at"] = 1_000_000.0 + 100
    assert journal.at_run_second(r, 6300, 1_000_000.0 + 100) == pytest.approx(1_000_000.0 + 100 + (6300 - 100))


def test_the_default_limits_are_the_new_numbers():
    lim = journal.Limits()
    assert (lim.tokens, lim.wall_s, lim.tool_calls) == (NEW["tokens"], NEW["wall_s"], NEW["tool_calls"])


# ---- 0.22.9 point 10: the pause clock (pure, with a fake run and a fake session) ----------------------------------------------
from types import SimpleNamespace as _NS  # noqa: E402

from semechka.work import runs as _runs  # noqa: E402
from semechka.work.journal import run_clock as _run_clock, run_deadline as _run_deadline  # noqa: E402


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def scalars(self):
        return self

    def all(self):
        return self.rows

    def __iter__(self):
        return iter(self.rows)


class _Sess:
    def __init__(self, agents):
        self.agents = agents

    def execute(self, q):
        return _Rows(self.agents)


def _paused_run(started=1000.0, budget=None):
    return _NS(started_at=started, budget=dict(budget or {"wall_s": 7200}), id="r")


def test_several_pauses_add_up_and_the_clock_stops_while_paused():
    run = _paused_run()
    _runs.mark_paused(run, 1100.0)                      # ran 100 s, paused
    assert _run_clock(run, 1500.0) == 100.0             # paused for 400 s: still 100 s of run time
    _runs.mark_resumed(_Sess([]), run, 1500.0)
    assert _run_clock(run, 1600.0) == 200.0             # 100 s more of run time
    _runs.mark_paused(run, 1700.0)
    _runs.mark_resumed(_Sess([]), run, 1900.0)         # second pause of 200 s
    assert run.budget["paused_s"] == 600.0
    assert _run_clock(run, 2000.0) == 400.0            # 1 000 s since the start, less the 600 s paused


def test_resume_twice_and_pause_twice_do_not_count_twice():
    run = _paused_run()
    _runs.mark_paused(run, 1100.0)
    _runs.mark_paused(run, 1200.0)                      # already paused: the first mark stands
    assert _runs.mark_resumed(_Sess([]), run, 1300.0) == 200.0
    assert _runs.mark_resumed(_Sess([]), run, 1400.0) == 0.0   # a second resume adds nothing
    assert run.budget["paused_s"] == 200.0


def test_stop_while_paused_keeps_the_run_clock_frozen():
    run = _paused_run()
    _runs.mark_paused(run, 1100.0)
    # the run is stopped while paused: its clock never moves after the pause, however late it is read
    assert _run_clock(run, 1100.0) == _run_clock(run, 9000.0) == 100.0


def test_restart_while_paused_keeps_the_pause_because_it_is_in_the_run_budget():
    run = _paused_run()
    _runs.mark_paused(run, 1100.0)
    restarted = _NS(started_at=run.started_at, budget=dict(run.budget), id="r")   # what a new process reads from the DB
    assert _run_clock(restarted, 1800.0) == 100.0
    _runs.mark_resumed(_Sess([]), restarted, 1800.0)
    assert _run_clock(restarted, 1900.0) == 200.0


def test_an_overnight_pause_does_not_inflate_the_run_clock():
    run = _paused_run()
    _runs.mark_paused(run, 1100.0)
    _runs.mark_resumed(_Sess([]), run, 1100.0 + 12 * 3600)  # paused for twelve hours
    assert _run_clock(run, 1100.0 + 12 * 3600 + 60) == 160.0


def test_old_runs_without_pause_values_count_all_their_time_as_before():
    run = _NS(started_at=1000.0, budget={"wall_s": 7200}, id="old")
    assert _run_clock(run, 1500.0) == 500.0
    assert _runs.mark_resumed(_Sess([]), run, 1600.0) == 0.0               # nothing to resume: no change


def test_a_run_already_past_its_limit_gets_no_extra_time_from_a_pause():
    run = _paused_run(started=10.0, budget={"wall_s": 600})
    _runs.mark_paused(run, 700.0)                        # 690 s of run time when it was paused: over the 600 s limit
    _runs.mark_resumed(_Sess([]), run, 5000.0)
    assert _run_clock(run, 5000.0) == 690.0            # still over: the pause does not buy time back


def test_approval_waits_are_not_extended_by_a_pause():
    # Approval timeouts are measured on the wall clock from the tool call's creation (engine._tick_tx), not on the run clock,
    # and an approval waiting in an agent carries no "until": a pause gives it nothing back.
    approval = _NS(waiting_on={"kind": "approval"}, status="waiting")
    wait = _NS(waiting_on={"kind": "wait", "until": 1500.0}, status="waiting")
    run = _paused_run()
    _runs.mark_paused(run, 1100.0)
    _runs.mark_resumed(_Sess([approval, wait]), run, 1300.0)
    assert approval.waiting_on == {"kind": "approval"}  # approval timeouts are unchanged
    assert wait.waiting_on["until"] == 1700.0           # the ordinary wait gets the 200 s back
