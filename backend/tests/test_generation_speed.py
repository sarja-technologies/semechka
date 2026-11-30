"""Tokens per second of a model reply (semechka/speed.py) as Chat and Work record it.

The rules under test: a speed is the model server's own figure when it sends one, else completion tokens over the time from
the first to the last token of the reply; never an estimate; never for a reply that took more than one model call; never
for a reply too short to time. Work keeps the speed on each saved model step, so it survives a reload, the transcript, the
snapshot and the replay. Older events (no speed) still read, with no speed shown.
"""
from __future__ import annotations

import asyncio
import time
import types

from semechka import speed
from semechka.routers import chat as chat_routes
from semechka.work import llm

from .work2_fakes import Reply, say, w2  # noqa: F401  (w2 is a fixture)


# ---- the rule ------------------------------------------------------------------------------------------------------------------
def test_server_speed_is_used_as_it_is_even_for_a_short_reply():
    assert speed.generation_speed(timings={"predicted_per_second": 41.2345}, completion_tokens=3, first_at=None, last_at=None) == (41.23, "backend")


def test_measured_speed_is_tokens_over_first_to_last_token():
    got = speed.generation_speed(timings=None, completion_tokens=100, first_at=10.0, last_at=12.0)
    assert got == (50.0, "measured by Semechka")


def test_no_usage_means_no_speed_never_an_estimate():
    assert speed.generation_speed(timings=None, completion_tokens=None, first_at=1.0, last_at=5.0) is None
    assert speed.generation_speed(timings={}, completion_tokens=None, first_at=1.0, last_at=5.0) is None


def test_a_very_short_reply_gets_no_measured_speed(monkeypatch):
    assert speed.generation_speed(timings=None, completion_tokens=3, first_at=1.0, last_at=1.01) is None   # too few tokens
    assert speed.generation_speed(timings=None, completion_tokens=100, first_at=1.0, last_at=1.2) is None   # too little time
    assert speed.generation_speed(timings=None, completion_tokens=100, first_at=1.0, last_at=1.0) is None    # no time at all


def test_retries_and_repair_turns_have_no_speed():
    assert speed.generation_speed(timings={"predicted_per_second": 50}, completion_tokens=100, first_at=1.0, last_at=3.0, calls=2) is None


def test_bad_server_figures_are_ignored():
    assert speed.generation_speed(timings={"predicted_per_second": 0}, completion_tokens=None, first_at=None, last_at=None) is None
    assert speed.generation_speed(timings={"predicted_per_second": float("nan")}, completion_tokens=None, first_at=None, last_at=None) is None
    assert speed.generation_speed(timings={"predicted_per_second": True}, completion_tokens=None, first_at=None, last_at=None) is None


def test_speed_fields_are_empty_without_a_speed():
    assert speed.speed_fields(None) == {}
    assert speed.speed_fields((12.5, "backend")) == {"tokens_per_s": 12.5, "tps_source": "backend"}


# ---- Work: the model call keeps the server's timings and the times of its tokens -----------------------------------------------
class _Adapter:
    """An adapter double: yields the given events, sleeping between them, so the call's clock can be read."""

    def __init__(self, events, gap=0.0):
        self.events, self.gap = events, gap

    async def chat_stream(self, real_id, msgs, params):
        for ev in self.events:
            if ev.get("type") == "delta" and self.gap:
                await asyncio.sleep(self.gap)
            yield ev


def _call_once(events, gap=0.0):
    plan = types.SimpleNamespace(adapter=_Adapter(events, gap), real_id="m")
    ticket = types.SimpleNamespace(abort=asyncio.Event())
    out = {"text": [], "reasoning": [], "calls": [], "finish": None, "error": None}

    async def go():
        client = llm.RouterModelClient.__new__(llm.RouterModelClient)   # _call needs no state of the client itself
        async for _ in client._call(plan, [], {}, asyncio.Event(), ticket, live=True, out=out):
            pass
    asyncio.run(go())
    return out


def test_the_call_records_the_server_timings_and_when_tokens_arrived():
    out = _call_once([{"type": "delta", "content": "Hel", "reasoning": ""}, {"type": "delta", "content": "lo", "reasoning": ""},
                      {"type": "done", "finish_reason": "stop", "usage": {"prompt_tokens": 9, "completion_tokens": 2},
                       "timings": {"predicted_per_second": 33.0}}], gap=0.01)
    assert out["timings"] == {"predicted_per_second": 33.0}
    assert out["first_at"] <= out["last_at"]
    assert speed.generation_speed(timings=out["timings"], completion_tokens=2, first_at=out["first_at"], last_at=out["last_at"]) == (33.0, "backend")


def test_a_measured_speed_leaves_out_the_time_before_the_first_token(monkeypatch):
    monkeypatch.setattr(speed, "MIN_SECONDS", 0.01)
    monkeypatch.setattr(speed, "MIN_TOKENS", 4)
    events = [{"type": "delta", "content": "w", "reasoning": ""} for _ in range(6)] + [
        {"type": "done", "finish_reason": "stop", "usage": {"prompt_tokens": 9, "completion_tokens": 6}}]
    out = _call_once(events, gap=0.02)
    got = speed.generation_speed(timings=out.get("timings"), completion_tokens=6, first_at=out["first_at"], last_at=out["last_at"])
    span = out["last_at"] - out["first_at"]
    assert got is not None and got[1] == "measured by Semechka"
    assert abs(got[0] - round(6 / span, 2)) < 1e-6
    assert span > 0 and got[0] < 6 / 0.02   # the span is the tokens' own time: shorter than the whole call with its gaps


def test_usage_event_carries_the_speed_and_keeps_seconds_as_budgets_read_them():
    ev = llm._usage_event(True, 10, 100, time.monotonic() - 3.0, None, 0, (50.0, "measured by Semechka"))
    assert ev.usage["tokens_per_s"] == 50.0 and ev.usage["tps_source"] == "measured by Semechka"
    assert ev.usage["seconds"] >= 3.0          # the whole call, queue included: the budget still uses this
    old = llm._usage_event(True, 10, 100, time.monotonic(), None, 1)
    assert "tokens_per_s" not in old.usage     # a retry: no speed


# ---- Chat: the same rule in the stored reply ---------------------------------------------------------------------------------
def test_chat_stats_use_the_server_speed_and_measure_only_when_timed(monkeypatch):
    monkeypatch.setattr(chat_routes, "_model_tech", lambda m, b: {})
    t0 = 100.0
    s = chat_routes._stats(None, None, {}, t0, 101.0, 105.0, {"usage": {"completion_tokens": 40}, "timings": {"predicted_per_second": 27.5}},
                           0, None, t_last=104.0)
    assert (s["tokens_per_s"], s["tps_source"]) == (27.5, "backend")
    s = chat_routes._stats(None, None, {}, t0, 101.0, 105.0, {"usage": {"completion_tokens": 40}}, 0, None, t_last=104.0)
    assert (s["tokens_per_s"], s["tps_source"]) == (round(40 / 3.0, 2), "measured by Semechka")
    s = chat_routes._stats(None, None, {}, t0, 101.0, 105.0, {"usage": {"completion_tokens": 2}}, 0, None, t_last=101.1)
    assert "tokens_per_s" not in s                       # a very short reply
    s = chat_routes._stats(None, None, {}, t0, None, 105.0, {}, 0, None, t_last=None)
    assert "tokens_per_s" not in s                       # nothing was streamed: no speed, and no zero


# ---- Work: the speed is saved with the step and read back from it -------------------------------------------------------------
def _lead(w, rid):
    from sqlalchemy import select

    from semechka.work.models import WkAgent
    return w.db(lambda s: s.execute(select(WkAgent).where(WkAgent.run_id == rid, WkAgent.parent_agent_id.is_(None))).scalars().first())


def _step_events(w2, rid):
    return [e for e in w2.events(rid) if e.get("type", e.get("event")) == "step"]


def test_the_saved_step_and_answer_keep_their_speed_through_transcript_snapshot_and_replay(w2, monkeypatch):
    monkeypatch.setattr(speed, "MIN_TOKENS", 1)
    monkeypatch.setattr(speed, "MIN_SECONDS", 0.0)
    real_stream = w2.model.stream

    async def timed(**kw):   # the fake model sends no timings: give its usage the speed a real server would have measured
        async for ev in real_stream(**kw):
            if getattr(ev, "kind", "") == "usage" and ev.usage:
                ev = type(ev)(kind="usage", usage={**ev.usage, "tokens_per_s": 42.5, "tps_source": "backend"})
            yield ev
    monkeypatch.setattr(w2.model, "stream", timed)

    cid = w2.conversation(mode="ask")
    w2.model.script("timed", lambda t, m, tools: say("The answer is 42.", usage=(120, 9)))
    out = w2.send(cid, "[[timed]] six times seven", strategy="single_agent", client_msg_id="speed-1")
    rid = out["run_id"]
    assert w2.wait_run(rid)["status"] == "succeeded"

    steps = [e for e in _step_events(w2, rid) if e.get("tokens_per_s") is not None]
    assert steps and steps[-1]["tokens_per_s"] == 42.5 and steps[-1]["tps_source"] == "backend"

    lead = _lead(w2, rid)
    tr = w2.api.get(f"/api/work/v2/runs/{rid}/agents/{lead.id}/transcript").json()
    answered = [x for x in tr["steps"] if x["kind"] == "assistant" and x["content"] == "The answer is 42."]
    assert answered and answered[-1]["tokens_per_s"] == 42.5

    snap = w2.api.get(f"/api/work/v2/runs/{rid}").json()
    assert snap["answer_speed"] == {"tokens_per_s": 42.5, "tps_source": "backend"}

    replay = [e for e in _step_events(w2, rid) if e.get("tokens_per_s") is not None]
    assert replay == steps                              # the same figures again after a reload of the events


def test_older_steps_without_a_speed_still_load_and_show_none(w2):
    cid = w2.conversation(mode="ask")
    w2.model.script("plain", lambda t, m, tools: say("Plain answer."))
    rid = w2.send(cid, "[[plain]] hello", strategy="single_agent", client_msg_id="speed-old")["run_id"]
    assert w2.wait_run(rid)["status"] == "succeeded"
    lead = _lead(w2, rid)
    tr = w2.api.get(f"/api/work/v2/runs/{rid}/agents/{lead.id}/transcript").json()
    assert tr["steps"] and all("tokens_per_s" not in x for x in tr["steps"])
    assert w2.api.get(f"/api/work/v2/runs/{rid}").json()["answer_speed"] is None
