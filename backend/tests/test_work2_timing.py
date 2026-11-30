"""Work 0.22.9, review round 2: the finishing schedule for short runs (B5, B6) and the stage order at every depth. Pure tests on
journal.finish_plan / stage with a controlled run (no clock needed)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from semechka.work import journal

WALLS = [7, 30, 60, 120, 600, 7200]
DEPTHS = [1, 2, 3, 4]


def _run(wall: int, depth: int, started: float = 1000.0) -> SimpleNamespace:
    return SimpleNamespace(id="r", started_at=started, budget={"wall_s": wall, "depth": depth})


@pytest.mark.parametrize("depth", DEPTHS)
@pytest.mark.parametrize("wall", WALLS)
def test_all_stages_fit_in_a_third_of_the_run_at_every_limit_and_depth(wall, depth):
    run = _run(wall, depth)
    p = journal.finish_plan(run)
    assert p["F"] <= wall // 3, p                                   # B5: the third is kept for every limit and depth
    assert p["D"] <= depth and (p["D"] == 0 or p["G"] >= journal.MIN_STAGE_S)
    assert p["block_end"] <= wall and p["block_start"] >= 0


@pytest.mark.parametrize("depth", DEPTHS)
@pytest.mark.parametrize("wall", WALLS)
def test_stages_are_in_order_and_contiguous(wall, depth):
    run = _run(wall, depth)
    p = journal.finish_plan(run)
    prev_end = None
    for d in range(p["D"], 0, -1):                                  # deepest first
        s0, s1 = journal.stage(run, d)
        assert s1 - s0 == p["G"]
        if prev_end is not None:
            assert s0 == prev_end
        prev_end = s1
    lead = journal.stage(run, 0)
    assert lead[1] == p["block_end"] and lead[0] == (prev_end if prev_end is not None else p["block_start"])


def test_the_default_7200_second_run_keeps_its_numbers():
    run = _run(7200, 2)
    p = journal.finish_plan(run)
    assert (p["W"], p["G"], p["D"], p["block_start"]) == (900, 750, 2, 4800.0)
    assert journal.stage(run, 1) == (5550.0, 6300.0)                # helpers under the lead keep working until 5 550 s
    assert journal.stage(run, 0) == (6300.0, 7200.0)


def test_a_60_second_run_leaves_the_lead_a_model_answer_or_says_it_cannot():
    p = journal.finish_plan(_run(60, 4))
    assert p["F"] <= 20
    assert p["answer_model"] is False                               # B6: 20 s is too short for a model answer: last-resort text
    assert journal.finish_plan(_run(600, 2))["answer_model"] is True


def test_closing_by_tokens_moves_the_block_to_the_closing_time():
    run = _run(7200, 2)
    run.budget["closing_at"] = 1000.0
    p = journal.finish_plan(run)
    assert p["block_start"] == 1000.0 and p["block_end"] == 1000.0 + p["F"]
