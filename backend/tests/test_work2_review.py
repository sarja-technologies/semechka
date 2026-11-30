"""Work 0.22.9, review fixes: how a call is charged when it is cut off or interrupted (A2), and the time an agent may use
(B1). Pure tests on the real runner functions; the end-to-end cut-off text is tested in test_work2_engine.py."""
from __future__ import annotations

from types import SimpleNamespace

from semechka.work import journal
from semechka.work.runner import AgentRunner, Turn


def _charge(res: Turn, reserved: int) -> tuple[int, int]:
    return AgentRunner._charged(res, reserved)


def test_a_call_cut_off_at_its_deadline_after_its_request_was_sent_is_charged_its_whole_reservation():
    assert sum(_charge(Turn(interrupted=True, cut_off=True, sent=True, prompt_est=5000, text="x" * 300), 9000)) == 9000


def test_a_call_cut_off_before_its_request_was_sent_costs_nothing():      # 0.22.9, round 5: the deadline had passed
    assert _charge(Turn(interrupted=True, cut_off=True, sent=False, prompt_est=5000), 9000) == (0, 0)


def test_a_call_the_person_interrupts_is_charged_prompt_plus_text_but_never_more_than_its_reservation():
    res = Turn(interrupted=True, text="a" * 3000, prompt_est=4000)            # prompt 4 000 + about 1 000 reply tokens (3 chars each)
    tin, tout = _charge(res, 10_000)
    assert tin == 4000 and 900 <= tout <= 1100
    assert sum(_charge(Turn(interrupted=True, text="a" * 3000, prompt_est=4000), 4500)) <= 4500


def test_reported_usage_is_recorded_exactly_even_above_the_reservation():
    res = Turn(usage={"prompt_tokens": 12_000, "completion_tokens": 900}, interrupted=True, prompt_est=3000)
    assert _charge(res, 5000) == (12_000, 900)


def test_a_failed_call_with_no_output_costs_nothing():                    # 0.22.9, round 5 (replaces the whole-reservation rule)
    from semechka.work.contracts import LLMEvent
    assert _charge(Turn(error=LLMEvent(kind="error", text="x"), sent=True), 7000) == (0, 0)


def test_a_failed_call_after_some_output_is_charged_as_an_interruption_is():  # 0.22.9, round 5
    from semechka.work.contracts import LLMEvent
    res = Turn(error=LLMEvent(kind="error", text="x"), text="a" * 3000, prompt_est=4000, sent=True)
    tin, tout = _charge(res, 10_000)
    assert tin == 4000 and 900 <= tout <= 1100


def test_an_agent_is_stopped_at_its_own_stage_end_not_at_the_run_end():
    # a 7 200 s run: the lead's end is the hard end, a depth-1 helper's is the end of its stage (5 550..6 300 s in the plan)
    run = SimpleNamespace(id="r", started_at=1000.0, budget={"wall_s": 7200, "depth": 2})
    lead = SimpleNamespace(depth=0)
    helper = SimpleNamespace(depth=1)
    t = journal._clock                              # save the clock itself (not the clock() function: that would recurse)
    journal._clock = lambda: 1000.0 + 5000.0          # run second 5 000
    try:
        assert AgentRunner._time_left(run, lead) == journal.finish_plan(run)["block_end"] - 5000.0
        assert AgentRunner._time_left(run, helper) == journal.stage(run, 1)[1] - 5000.0
        assert AgentRunner._time_left(run, helper) < AgentRunner._time_left(run, lead)
    finally:
        journal._clock = t
