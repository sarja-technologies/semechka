"""Work 0.22.9: the 'Not saved' list names only the saves that did not happen. An edit that failed on its arguments and a
delete that failed do not appear in it."""
from __future__ import annotations

from .work2_fakes import call, say, w2  # noqa: F401  (w2 is a fixture)


def _script(w2, steps):  # noqa: F811
    def lead(turn, m, tools):
        if turn < len(steps):
            name, args = steps[turn]
            return call(name, **args)
        return say("LEAD DONE")
    w2.model.script("lead", lead)


def test_a_failed_edit_on_its_arguments_is_not_listed_as_not_saved(w2):  # noqa: F811
    cid = w2.conversation(mode="full")
    _script(w2, [("write_file", {"path": "a.md", "content": "one line"}),
                 ("edit_file", {"path": "a.md", "old_text": "text that is not there", "new_text": "x"})])
    rid = w2.send(cid, "[[lead]] save a file")["run_id"]
    run = w2.wait_run(rid, timeout=60)
    assert run["status"] == "succeeded", run["status"]
    assert "Not saved" not in w2.messages(cid)[-1][1], w2.messages(cid)[-1][1]


def test_a_failed_delete_is_never_listed_as_not_saved(w2):  # noqa: F811
    cid = w2.conversation(mode="full")
    _script(w2, [("write_file", {"path": "a.md", "content": "one line"}),
                 ("delete_file", {"path": "missing.md"})])
    rid = w2.send(cid, "[[lead]] save a file")["run_id"]
    run = w2.wait_run(rid, timeout=60)
    assert run["status"] == "succeeded", run["status"]
    assert "Not saved" not in w2.messages(cid)[-1][1], w2.messages(cid)[-1][1]


def test_a_failed_write_is_still_listed(w2):  # noqa: F811
    cid = w2.conversation(mode="full")
    _script(w2, [("write_file", {"path": "../outside.md", "content": "x"})])
    rid = w2.send(cid, "[[lead]] save outside")["run_id"]
    w2.wait_run(rid, timeout=60)
    assert "Not saved: ../outside.md: failed" in w2.messages(cid)[-1][1], w2.messages(cid)[-1][1]
