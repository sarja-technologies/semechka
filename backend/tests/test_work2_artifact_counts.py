"""A run's saved artifacts: its snapshot carries the records and their count, the run list carries the count (one query for
all the runs it lists), and another person's run shows neither. The chat uses these instead of replaying the run's events
just to know whether it saved anything (WorkConversation: the Artifacts link, the panel's list)."""
from __future__ import annotations

from sqlalchemy import select

from semechka.work.models import WkAgent, WkToolCall

from .conftest import make_user
from .work2_fakes import say, w2, wait_until  # noqa: F401  (w2 is a fixture)

BASE = "/api/work/v2"


def _save(w, rid: str, artifacts: list, *, step: int = 1) -> None:
    """Record a tool call of the run's lead that saved these artifacts (what the runner keeps after a tool call)."""
    def add(s):
        lead = s.execute(select(WkAgent).where(WkAgent.run_id == rid, WkAgent.parent_agent_id.is_(None))).scalars().first()
        s.add(WkToolCall(run_id=rid, agent_id=lead.id, step_n=step, idx=0, tool="write_file", status="succeeded", artifacts=artifacts))
        s.commit()
    w.db(add)


def _run(w, tag: str) -> str:
    cid = w.conversation(mode="ask")
    w.model.script(tag, lambda t, m, tools: say("Done."))
    rid = w.send(cid, f"[[{tag}]] make the files", strategy="single_agent", client_msg_id=f"art-{tag}")["run_id"]
    assert w.wait_run(rid)["status"] == "succeeded"
    return rid


def test_the_snapshot_counts_the_saved_artifacts(w2):
    rid = _run(w2, "arts")
    other = _run(w2, "none")
    _save(w2, rid, [{"artifact_id": "wka_1", "title": "Report", "kind": "report"}, {"artifact_id": "wka_2", "title": "Chart", "kind": "chart"}])
    _save(w2, rid, [], step=2)                      # a call that saved nothing adds nothing
    snap = w2.api.get(f"{BASE}/runs/{rid}").json()
    assert snap["artifact_count"] == 2
    assert [(a["artifact_id"], a["title"], a["run_id"]) for a in snap["artifacts"]] == [("wka_1", "Report", rid), ("wka_2", "Chart", rid)]
    assert w2.api.get(f"{BASE}/runs/{other}").json()["artifact_count"] == 0


def test_the_run_lists_carry_no_artifact_count(w2, monkeypatch):
    """The lists do not count artifacts (the web reads the count from a run's snapshot). The active list is polled every few
    seconds, so it must not read the artifact records at all. A run that is still working is in the active list (held open
    here by a reply that waits), so the active check can fail."""
    from semechka.work import runs as runs_mod
    rid = _run(w2, "lists")
    _save(w2, rid, [{"artifact_id": "wka_3", "title": "Notes", "kind": "document"}])
    cid = w2.conversation(mode="ask")
    w2.model.script("held", lambda t, m, tools: say("Still going.", delay=60))
    live = w2.send(cid, "[[held]] keep working", strategy="single_agent", client_msg_id="art-held")["run_id"]
    calls = []
    real = runs_mod.artifact_records
    monkeypatch.setattr(runs_mod, "artifact_records", lambda *a, **k: calls.append(1) or real(*a, **k))
    try:
        listed = w2.api.get(f"{BASE}/runs", params={"active": 0}).json()
        assert rid in [r["id"] for r in listed]
        assert all("artifact_count" not in r for r in listed)
        active = wait_until(lambda: [r for r in w2.api.get(f"{BASE}/runs", params={"active": 1}).json() if r["id"] == live],
                            timeout=10, what="the working run in the active list")
        assert all("artifact_count" not in r for r in active)
        assert calls == []
    finally:
        w2.api.post(f"{BASE}/runs/{live}/cancel")
        w2.wait_run(live, timeout=30)


def test_another_persons_run_shows_no_artifacts_and_no_count(w2, app):
    rid = _run(w2, "private")
    _save(w2, rid, [{"artifact_id": "wka_9", "title": "Private", "kind": "report"}])
    bob = make_user(w2.api, app, "bob-artifacts@example.test", role="platform_admin")   # a person with Work: another person's run answers 404, not the gate's 403
    assert bob.get(f"{BASE}/runs/{rid}").status_code == 404
    assert rid not in [r["id"] for r in bob.get(f"{BASE}/runs").json()]
    assert w2.api.get(f"{BASE}/runs/{rid}").json()["artifact_count"] == 1
