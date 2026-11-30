"""Work 0.22.9: file_refusal by task. 'Above' and 'below' are worked out from tasks, so every attempt at a task counts, at any
depth. Only the rule itself is tested here (rows in memory); test_work2_file_owner.py runs it through real runs."""
from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from semechka.work import runs
from semechka.work.models import WkAgent


class Rows:
    """The two lookups the rule makes: s.get, and the tasks of the run (nothing depends on anything here)."""

    def __init__(self):
        self.agents, self.tasks = {}, {}

    def task(self, key, status="running"):
        self.tasks[key] = NS(id=key, key=key, title=f"Task {key}", status=status, depends_on=[])

    def agent(self, aid, task, parent=None, status="running"):
        self.agents[aid] = NS(id=aid, task_id=task, parent_agent_id=parent, title=aid, status=status)

    def get(self, model, rid):
        return (self.agents if model is WkAgent else self.tasks).get(rid)

    def execute(self, *_a):
        return NS(scalars=lambda: list(self.tasks.values()))


@pytest.fixture
def rows():
    """Lead -> parent P (attempt 1 failed, attempt 2 runs) -> child C -> grandchild G; sibling S is next to P."""
    r = Rows()
    for key in ("lead", "P", "C", "G", "S"):
        r.task(key)
    r.agent("lead", "lead")
    r.agent("p1", "P", "lead", status="failed")
    r.agent("p2", "P", "lead")
    r.agent("c_old", "C", "p1")                  # started by P's first attempt
    r.agent("c_new", "C", "p2")                  # started by P's second attempt
    r.agent("g", "G", "c_new")
    r.agent("s", "S", "lead")
    return r


def _refusal(monkeypatch, rows, owner, caller, op):
    monkeypatch.setattr(runs, "file_owner", lambda *_a: owner)
    return runs.file_refusal(None, rows, NS(id="run"), rows.agents[caller], "a.md", op)


@pytest.mark.parametrize("op", ["write", "edit", "delete"])
@pytest.mark.parametrize("owner,caller", [("lead", "s"), ("lead", "c_new"), ("lead", "g"), ("p2", "g"),   # below, at any depth
                                          ("p1", "c_new"), ("p1", "g"), ("p2", "c_old"),                  # another attempt above
                                          ("p1", "p2"), ("c_old", "c_new")])                              # the same task
def test_agents_below_the_owners_task_and_its_other_attempts_may_change_the_file(monkeypatch, rows, owner, caller, op):
    assert _refusal(monkeypatch, rows, owner, caller, op) is None


@pytest.mark.parametrize("op", ["write", "edit", "delete"])
@pytest.mark.parametrize("owner,caller", [("s", "p2"), ("p2", "s"), ("s", "c_new"), ("c_new", "lead"), ("c_new", "p2"),
                                          ("c_old", "p2")])
def test_everyone_else_is_refused_while_the_owners_task_is_open(monkeypatch, rows, owner, caller, op):
    msg = _refusal(monkeypatch, rows, owner, caller, op)
    assert msg and "unfinished task" in msg and rows.tasks[rows.agents[owner].task_id].title in msg, msg


@pytest.mark.parametrize("op", ["write", "edit", "delete"])
@pytest.mark.parametrize("owner,caller", [("c_old", "p2"), ("c_new", "p1"), ("c_new", "lead"), ("g", "p1")])
def test_after_it_ends_every_attempt_above_may_change_it(monkeypatch, rows, owner, caller, op):
    rows.tasks[rows.agents[owner].task_id].status = "succeeded"
    assert _refusal(monkeypatch, rows, owner, caller, op) is None


def test_after_it_ends_a_sibling_may_edit_but_not_replace_or_delete(monkeypatch, rows):
    rows.tasks["P"].status = "succeeded"
    assert _refusal(monkeypatch, rows, "p2", "s", "edit") is None
    for op in ("write", "delete"):
        assert "not replaced" in (_refusal(monkeypatch, rows, "p2", "s", op) or "")
