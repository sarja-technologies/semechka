"""Tests for Backend Stream B2:
- Unified event types and monotonic per-run seq counter
- Ordered per-run asyncio.Queue emitter coroutine (causal order under varying DB latency)
- EventHub Live snapshot recovery for stdout & status, plus SSE ordering & deduplication
- Full step prose (>20k chars), real-only reasoning_summary, and _graceful_lead_tx reasoning accuracy
- Enriched agent_started / agent_status / agent_finished and source_added (with safe favicon_url)
- _save_generated_deliverable with non-persistent ExecBackend (SparkSandboxBackend) and video artifact kind
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from semechka.work import deps2, events, profiles, runner, runs
from semechka.work.contracts import LLMEvent, ModelCaps, ModelInfo, ToolCtx
from semechka.work.execution import ExecRefused
from semechka.work.models import WkAgent, WkEvent, WkRun, WorkArtifact2
from semechka.work.tools import core as core_tools
from semechka.work.tools import media as media_tools
from semechka.work.tools import research as research_tools

from .test_work2_research import FakeResearch, make_ctx, page
from .work2_fakes import Reply, call, say, w2, wait_until  # noqa: F401


def _parse_sse(raw_chunks: list[str]) -> list[dict]:
    out = []
    for chunk in raw_chunks:
        ev_name, ev_id, data_lines = None, None, []
        for line in chunk.splitlines():
            if line.startswith("event:"):
                ev_name = line.split(":", 1)[1].strip()
            elif line.startswith("id:"):
                ev_id = int(line.split(":", 1)[1].strip())
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].strip())
        if data_lines:
            obj = json.loads("\n".join(data_lines))
            if ev_name:
                obj.setdefault("event", ev_name)
            if ev_id is not None:
                obj.setdefault("id", ev_id)
            out.append(obj)
    return out


def test_event_types_and_monotonic_seq(w2):
    expected_new = {
        "reasoning_summary", "message_start", "artifact_created", "artifact_updated",
        "task_progress", "error", "cancelled",
    }
    expected_existing = {
        "run_status", "plan_updated", "task_status", "agent_started", "agent_status", "agent_finished",
        "step", "tool_call", "tool_result", "activity", "source_added", "artifact_added", "message",
    }
    assert expected_new <= events.TYPES
    assert expected_existing <= events.TYPES

    cid = w2.conversation(mode="full")
    w2.model.script("seq", lambda t, m, tools: say("ok"))
    rid1 = w2.send(cid, "[[seq]] run 1", strategy="single_agent")["run_id"]
    w2.wait_run(rid1)
    rid2 = w2.send(cid, "[[seq]] run 2", strategy="single_agent")["run_id"]
    w2.wait_run(rid2)

    evs1 = w2.events(rid1)
    evs2 = w2.events(rid2)
    seqs1 = [e["seq"] for e in evs1]
    seqs2 = [e["seq"] for e in evs2]
    assert seqs1 == list(range(1, len(seqs1) + 1))
    assert seqs2 == list(range(1, len(seqs2) + 1))
    ids1 = [e["id"] for e in evs1]
    assert ids1 == sorted(ids1) and len(set(ids1)) == len(ids1)


@pytest.mark.asyncio
async def test_ordered_emitter_queue_preserves_causal_order(w2, monkeypatch):
    cid = w2.conversation(mode="full")
    w2.model.script("ord", lambda t, m, tools: say("done"))
    rid = w2.send(cid, "[[ord]] setup", strategy="single_agent")["run_id"]
    w2.wait_run(rid)

    def get_run_agent(s):
        run = s.get(WkRun, rid)
        lead = runs.lead_of(s, rid)
        s.expunge(run)
        s.expunge(lead)
        return run, lead

    run, lead = w2.db(get_run_agent)
    with w2.st.db.session(write=True) as s:
        a = s.get(WkAgent, lead.id)
        a.status = "running"
        epoch = a.lease_epoch

    r = runner.AgentRunner(w2.sup, lead.id, epoch)
    r._emits["wc_ord"] = []
    delays = [0.06, 0.01, 0.0]
    real_in_db = runner.in_db

    async def delayed_in_db(fn, *a, **kw):
        if delays:
            await asyncio.sleep(delays.pop(0))
        return await real_in_db(fn, *a, **kw)

    monkeypatch.setattr(runner, "in_db", delayed_in_db)
    emit = r._emitter(run, lead, "wc_ord")
    emit("notice", {"kind": "step_order", "order": 1})
    emit("notice", {"kind": "step_order", "order": 2})
    emit("notice", {"kind": "step_order", "order": 3})
    await r._drain_emits("wc_ord", rid)

    with w2.st.db.session() as s:
        rows = [e for e in events.since(w2.st, s, rid, run.org_id, 0) if e.get("kind") == "step_order"]
    assert [row["order"] for row in rows] == [1, 2, 3]
    assert [row["seq"] for row in rows] == sorted(row["seq"] for row in rows)


@pytest.mark.asyncio
async def test_live_stdout_and_status_snapshot_recovery_and_dedupe(w2):
    assert events.LIVE_PARTS == ("reasoning", "text", "args", "stdout", "status")
    cid = w2.conversation(mode="full")
    w2.model.script("snap", lambda t, m, tools: say("ready"))
    rid = w2.send(cid, "[[snap]] test", strategy="single_agent")["run_id"]
    w2.wait_run(rid)

    run, lead = w2.db(lambda s: (
        (lambda r, a: (s.expunge(r), s.expunge(a), (r, a))[2])(s.get(WkRun, rid), runs.lead_of(s, rid))
    ))
    with w2.st.db.session(write=True) as s:
        s.get(WkRun, rid).status = "running"

    h = events.hub(w2.st)
    h.begin(rid, lead.id)
    h.status(rid, lead.id, "Loading qwen3 (4 s)")
    h.delta(rid, lead.id, "stdout", "stdout line 1\n", "wc_cmd1")
    h.delta(rid, lead.id, "stdout", "stdout line 2\n", "wc_cmd1")

    peek = h.peek(rid, lead.id)
    assert peek is not None
    assert peek["status"] == "Loading qwen3 (4 s)"
    assert "stdout line 2" in peek["stdout"]

    async def never_disconnected():
        return False

    stream = events.sse(w2.st, run_id=rid, org_id=run.org_id, since_id=run.last_event_id,
                        focus={lead.id}, is_disconnected=never_disconnected, include_reasoning=True)
    raw = []
    # Consume retry + initial snapshot frames (begin, status, stdout)
    for _ in range(4):
        raw.append(await stream.__anext__())

    # Push a duplicate stdout frame at offset 0 (simulating buffered flush after snapshot) and a fresh chunk
    h.delta(rid, lead.id, "stdout", "stdout line 3\n", "wc_cmd1")
    h.flush(rid, lead.id)
    # Also inject a synthetic duplicate frame directly on subscriber to verify SSE high-water dedupe
    with h._lock:
        for sb in h._subs.get(rid, ()):
            sb.push({"type": "delta", "run_id": rid, "agent_id": lead.id, "kind": "stdout",
                     "text": "stdout line 1\nstdout line 2\n", "offset": 0, "tool_call_id": "wc_cmd1"})

    raw.append(await stream.__anext__())
    h.end_call(rid, lead.id, "wc_cmd1")
    with w2.st.db.session(write=True) as s:
        s.get(WkRun, rid).status = "succeeded"
    h.publish(rid)

    async for item in stream:
        raw.append(item)
        if item == ": end\n\n":
            break

    parsed = _parse_sse(raw)
    statuses = [e for e in parsed if e.get("kind") == "status"]
    stdouts = [e for e in parsed if e.get("kind") == "stdout"]
    assert statuses and statuses[0]["text"] == "Loading qwen3 (4 s)"
    combined_stdout = "".join(e["text"] for e in stdouts)
    assert combined_stdout == "stdout line 1\nstdout line 2\nstdout line 3\n"
    assert all(e.get("tool_call_id") == "wc_cmd1" for e in stdouts)


@pytest.mark.asyncio
async def test_sse_drains_live_before_durable_and_skips_superseded(w2):
    cid = w2.conversation(mode="full")
    w2.model.script("ord2", lambda t, m, tools: say("ok"))
    rid = w2.send(cid, "[[ord2]] init", strategy="single_agent")["run_id"]
    w2.wait_run(rid)

    run, lead = w2.db(lambda s: (
        (lambda r, a: (s.expunge(r), s.expunge(a), (r, a))[2])(s.get(WkRun, rid), runs.lead_of(s, rid))
    ))
    start_pos = run.last_event_id
    with w2.st.db.session(write=True) as s:
        s.get(WkRun, rid).status = "running"

    h = events.hub(w2.st)
    h.begin(rid, lead.id)
    h.delta(rid, lead.id, "text", "Hello world")

    async def never_disconnected():
        return False

    # Subscribe while live frame exists, and BEFORE first read, commit durable step + agent_finished
    stream = events.sse(w2.st, run_id=rid, org_id=run.org_id, since_id=start_pos,
                        focus={lead.id}, is_disconnected=never_disconnected)
    retry_line = await stream.__anext__()
    assert retry_line == "retry: 2000\n\n"

    # Now commit durable step and terminal run_status before the first _read executes
    h.end(rid, lead.id)
    with w2.st.db.session(write=True) as s:
        r_row = s.get(WkRun, rid)
        a_row = s.get(WkAgent, lead.id)
        events.add(w2.st, s, run_id=rid, org_id=run.org_id, type="step",
                   payload={"n": 9, "text": "Hello world", "has_reasoning": False, "reasoning_units": 0},
                   agent_id=lead.id, task_id=a_row.task_id)
        events.add(w2.st, s, run_id=rid, org_id=run.org_id, type="agent_finished",
                   payload={"agent": runs.agent_out(a_row)}, agent_id=lead.id, task_id=a_row.task_id)
        r_row.status = "succeeded"

    chunks = []
    async for item in stream:
        chunks.append(item)
        if item == ": end\n\n":
            break

    evs = _parse_sse(chunks)
    kinds_and_types = [(e.get("event") or e.get("type"), e.get("kind")) for e in evs]
    # Live delta frames (begin, text) MUST appear BEFORE durable step & agent_finished
    text_idx = kinds_and_types.index(("delta", "text"))
    step_idx = next(i for i, (t, _k) in enumerate(kinds_and_types) if t == "step")
    fin_idx = next(i for i, (t, _k) in enumerate(kinds_and_types) if t == "agent_finished")
    assert text_idx < step_idx < fin_idx


def test_step_full_prose_real_only_reasoning_summary_and_graceful_stop(w2):
    long_prose = ("Detailed engineering analysis paragraph. " * 1100).strip()
    assert len(long_prose) > 40_000

    cid = w2.conversation(mode="full")
    w2.model.script("prose", lambda t, m, tools: say(long_prose))
    rid = w2.send(cid, "[[prose]] long report", strategy="single_agent")["run_id"]
    w2.wait_run(rid)

    evs = w2.events(rid)
    steps = [e for e in evs if e.get("event") == "step"]
    rsums = [e for e in evs if e.get("event") == "reasoning_summary"]
    assert len(steps) == 1
    assert len(steps[0]["text"]) == len(long_prose) > 20_000
    assert steps[0]["has_reasoning"] is False
    assert steps[0]["reasoning_units"] == 0
    assert "reasoning_summary" not in steps[0]
    assert rsums == []

    # Now test genuine reasoning via _record_tx and _graceful_lead_tx
    run, lead = w2.db(lambda s: (
        (lambda r, a: (s.expunge(r), s.expunge(a), (r, a))[2])(s.get(WkRun, rid), runs.lead_of(s, rid))
    ))
    snap = runner.Snap(
        run=run, agent=lead, user_id=run.user_id, principal=None, steps=[], calls=[],
        info=ModelInfo(id=lead.model_id, real_id="m", label="Test Model", family="Test",
                       backend_id="b1", backend_kind="llamacpp", state="loaded",
                       caps=ModelCaps(tools="native", reasoning=True, context=32768, work_ready=True)),
        L=runner.limits(w2.st, None) if False else SimpleNamespace(output_chars=12000),
        workspace_id="ws1",
    )

    with w2.st.db.session(write=True) as s:
        a = s.get(WkAgent, lead.id)
        a.status = "running"
        r = runner.AgentRunner(w2.sup, lead.id, a.lease_epoch)
        turn = runner.Turn(
            text="Final answer.",
            reasoning="<think>**Inspect** `events.py` ordering first. Then verify [SSE](https://example.com) snapshots. Extra third sentence.</think>",
            seconds=1.2,
        )
        r._record_tx(s, snap, turn, 0, {})
        # Also test _graceful_lead_tx with real reasoning
        a2 = s.get(WkAgent, lead.id)
        a2.status = "running"
        s.get(WkRun, rid).status = "running"
        turn_g = runner.Turn(text="Graceful summary.", reasoning="Check open tasks. Summarize progress.", seconds=0.4)
        r._graceful_lead_tx(s, snap, turn_g, 0, ["task 1"], ["task 2"])

    with w2.st.db.session() as s:
        all_evs = events.since(w2.st, s, rid, run.org_id, 0)
    new_steps = [e for e in all_evs if e["type"] == "step" and e.get("has_reasoning")]
    new_rsums = [e for e in all_evs if e["type"] == "reasoning_summary"]
    assert len(new_steps) == 2
    assert len(new_rsums) == 2
    for st_ev in new_steps:
        assert st_ev["has_reasoning"] is True
        assert st_ev["reasoning_units"] > 0
        assert isinstance(st_ev.get("reasoning_summary"), str) and len(st_ev["reasoning_summary"]) <= 240
        assert "**" not in st_ev["reasoning_summary"] and "<think>" not in st_ev["reasoning_summary"]
    graceful_step = next(e for e in new_steps if e.get("finish_reason") == "graceful_stop")
    assert "Check open tasks." in graceful_step["reasoning_summary"]


def test_enriched_agent_events_and_subagent_lifecycle(w2):
    cid = w2.conversation(mode="full")

    def lead_script(turn, m, tools):
        if turn == 0:
            return call("spawn_agent", title="Market Data Audit", brief="Check Q4 metrics", role="research")
        if turn == 1:
            return call("wait_for")
        return say("All research complete.")

    w2.model.script("lead_ag", lead_script)
    w2.model.script("sub_ag", lambda t, m, tools: say("Audited Q4."))
    rid = w2.send(cid, "[[lead_ag]] run subagent", strategy="auto")["run_id"]
    w2.wait_run(rid)

    evs = w2.events(rid)
    started = [e for e in evs if e.get("event") == "agent_started"]
    statuses = [e for e in evs if e.get("event") == "agent_status"]
    finished = [e for e in evs if e.get("event") == "agent_finished"]
    assert len(started) >= 2 and len(finished) >= 2
    assert any(e.get("ui_status") == "queued" for e in statuses)

    for ev in started + statuses + finished:
        assert isinstance(ev.get("name"), str) and ev["name"]
        assert isinstance(ev.get("role"), str) and ev["role"]
        assert isinstance(ev.get("title"), str) and ev["title"]
        assert "model_id" in ev and ev.get("model_label")
        assert isinstance(ev.get("icon_key"), int) and 0 <= ev["icon_key"] <= 5
        assert ev.get("ui_status") in ("queued", "working", "done", "failed", "cancelled")
        assert "started_at" in ev and "finished_at" in ev and "error" in ev and "summary" in ev

    # Determinism: same agent_id always gets the same icon_key across started and finished
    sub_start = next(e for e in started if e.get("role") == "research")
    sub_fin = next(e for e in finished if e.get("agent_id") == sub_start["agent_id"])
    assert sub_start["icon_key"] == sub_fin["icon_key"]
    assert sub_start["ui_status"] == "working"
    assert sub_fin["ui_status"] == "done"


@pytest.mark.asyncio
async def test_enriched_source_added_and_safe_favicon(st):
    assert events.safe_favicon_url("https://docs.python.org/3/") == "/api/work/v2/favicon?domain=docs.python.org"
    for bad in (
        "http://localhost:8000/a",
        "http://127.0.0.1/a",
        "http://10.0.0.5/a",
        "http://8.8.8.8/",
        "http://[::1]/a",
        "http://2130706433/",
        "http://service.local/api",
        "workspace://docs/report.pdf",
        "javascript:alert(1)",
    ):
        assert events.safe_favicon_url(bad) is None, f"Expected None for {bad}"

    url = "https://www.example.org/research-paper"
    emitted: list[tuple[str, dict]] = []
    fr = FakeResearch(
        pages={url: page("Detailed analysis of battery recycling economics in Europe.", title="Battery Recycling")},
        results=[{"url": url, "title": "Battery Recycling", "snippet": "EU recycling data"}],
    )
    ctx = make_ctx(st, research=fr, events=emitted)
    await research_tools.research_tools()[0].handler(ctx, {"q": "battery recycling europe"})
    fetch_tool = next(t for t in research_tools.research_tools() if t.name == "fetch_url")
    await fetch_tool.handler(ctx, {"url": url})

    src_events = [p for k, p in emitted if k == "source_added"]
    assert len(src_events) == 1
    ev = src_events[0]
    assert ev["domain"] == "example.org"
    assert ev["favicon_url"] == "/api/work/v2/favicon?domain=example.org"
    assert ev["query"] == "battery recycling europe"
    assert ev["tool_call_id"] == ctx.tool_call_id
    assert ev["agent_id"] == ctx.agent_id
    assert ev["kind"] == "web"
    assert "battery recycling economics" in ev["snippet"].lower()


@pytest.mark.asyncio
async def test_save_generated_deliverable_non_persistent_exec_and_video_kind(w2, monkeypatch):
    class SparkLikeExec:
        name = "spark"
        capabilities = {"exec"}

        async def ensure_workspace(self, workspace_id: str, **kw):
            raise ExecRefused("The Spark sandbox has no persistent workspace.")

        async def write_file(self, workspace_id: str, path: str, data: bytes):
            raise ExecRefused("The Spark sandbox has no persistent workspace.")

    cid = w2.conversation(mode="full")
    w2.model.script("art", lambda t, m, tools: say("ok"))
    rid = w2.send(cid, "[[art]] prep", strategy="single_agent")["run_id"]
    w2.wait_run(rid)
    run, lead = w2.db(lambda s: (
        (lambda r, a: (s.expunge(r), s.expunge(a), (r, a))[2])(s.get(WkRun, rid), runs.lead_of(s, rid))
    ))

    emitted: list[tuple[str, dict]] = []
    ctx = ToolCtx(
        st=w2.st, run_id=rid, agent_id=lead.id, tool_call_id="wc_doc1", idempotency_key="idem_doc1",
        user_id=run.user_id, org_id=run.org_id, profile_id=run.profile_id, project_id=run.project_id,
        conversation_id=run.conversation_id, workspace_id="ws_spark", mode="full", depth=0,
        exec=SparkLikeExec(), research=None, emit=lambda k, p: emitted.append((k, p)), cancel=asyncio.Event(),
    )
    res = await core_tools._create_document(ctx, {
        "title": "Spark Deliverable",
        "blocks": [{"type": "paragraph", "text": "Saved directly via profiles.save_artifact."}],
    })
    assert not res.is_error
    assert len(res.artifacts) == 1
    art_ref = res.artifacts[0]
    assert res.data["path"] == ""
    art_events = [p for k, p in emitted if k == "artifact_added"]
    assert len(art_events) == 1
    ae = art_events[0]
    assert ae["artifact_id"] == art_ref.artifact_id
    assert ae["agent_id"] == lead.id
    assert ae["tool_call_id"] == "wc_doc1"
    assert ae["version_n"] == 1
    assert isinstance(ae["created_at"], float)

    # Verify video artifact kind preservation via tools/media.py::_generate
    from semechka import media_svc
    from semechka.media_models import MediaAsset, MediaJob

    def seed_media(s):
        job = MediaJob(id="mj_vid1", user_id=run.user_id, model_id="m_vid", backend_id="b_vid",
                       kind="video", status="completed")
        asset = MediaAsset(id="ma_vid1", user_id=run.user_id, job_id="mj_vid1", kind="video",
                           model_id="m_vid", mime="video/mp4", size=12)
        s.add(job)
        s.add(asset)
        s.flush()
        return job.id

    jid = w2.db(seed_media)
    monkeypatch.setattr(media_tools, "_queue", lambda _ctx, _kind, _args: (lambda _s: (jid, "VideoGen")))
    monkeypatch.setattr(media_svc, "read_asset", lambda _st, _a: b"\x00\x00\x00\x18ftypmp42")

    vres = await media_tools._generate(ctx, {"prompt": "Ocean waves", "title": "Waves Clip"}, "video")
    assert len(vres.artifacts) == 1
    assert vres.artifacts[0].kind == "video"
    with w2.st.db.session() as s:
        assert s.get(WorkArtifact2, vres.artifacts[0].artifact_id).kind == "video"
