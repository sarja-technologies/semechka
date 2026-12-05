"""Unified streaming ModelClient for Semechka Work (workstream "models"): contracts.ModelClient over the SAME backend adapters
and scheduler Chat uses (backends_svc.adapter_for + st.scheduler.slot), so queueing, priority and fairness are shared.

What it adds for agents:
  * tool calling by measured capability (modelcaps): native tool_calls when verified (the llama.cpp tools gate accepts the
    registry's word: params["tools_gate"] = "registry"), otherwise a strict JSON-action protocol with a tolerant parser and ONE
    repair turn. Either way the caller receives complete LLMEvent(kind="tool_call") events in OpenAI form
    {"id", "name", "arguments": <json string>}; a call whose tool name or arguments do not match the schemas carries
    "error": <reason for the model> (native mode) so the agent loop can answer it with a tool error and let the model retry;
    in JSON mode an invalid action costs the repair turn, then error_kind "bad_output";
  * response_format passthrough on backends that forward it (llama.cpp grammar, OpenAI-compatible), prompt emulation on the
    others (Yaob), and validation of the answer against the JSON schema with one repair turn;
  * a per-model concurrency cap = the router's `parallel` slots for that model (scheduler model_limit);
  * error classes: transient | busy | context_overflow | unavailable | bad_output | permanent (classify());
  * cancellation: setting `cancel` closes the HTTP stream at once (the router stops generating) and ends with
    LLMEvent("done", finish_reason="cancelled"), also while the call is still waiting in the queue or for a model load.

Event order: status* (queue / loading) -> (text | reasoning)* -> tool_call* -> usage -> done, or ... -> error (terminal).
In JSON-protocol mode and whenever response_format is given, text is delivered once, after validation (not token by token).
No UsageEvent rows are written here: the engine charges budgets from the `usage` event.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass
from typing import AsyncIterator

import httpx

from ..adapters import AdapterError
from ..backends_svc import adapter_for
from ..speed import generation_speed, speed_fields
from ..models import Backend, Model, User
from ..scheduler import QueueCancelled, QueueError, QueueFull, QueueTimeout
from . import modelcaps, proto
from .contracts import LLMEvent, ModelCaps, ModelClient

log = logging.getLogger("semechka.work.llm")
ERROR_KINDS = ("transient", "busy", "context_overflow", "unavailable", "bad_output", "permanent")
EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")

_CTX = re.compile(r"exceeds the available context size|exceed_context_size|context[_ ]length[_ ]exceeded|maximum context length|"
                  r"context (window|size|length) (is )?(exceeded|too (small|long))|prompt is too long|too many tokens", re.I)
_BUSY = re.compile(r"\b429\b|too many requests|rate.?limit|\bbusy\b|no (free|available) slots?|overloaded|not enough (free )?memory|"
                   r"out of memory|insufficient memory", re.I)
_TRANSIENT = re.compile(r"stopped answering|did not answer|unreachable|connect|timed? ?out|not loaded|is loading|temporar|reset by peer|"
                        r"stopped while it was loading", re.I)
_STATUS = re.compile(r"(?:Backend returned|answered|HTTP) (\d{3})")


def classify(err: BaseException | str, kind: str | None = None) -> str:
    """Map an adapter / queue failure to an LLMEvent.error_kind. The engine retries transient and busy (busy: later, with
    back-off), compacts on context_overflow, picks another model on unavailable, and fails the step on permanent."""
    if isinstance(err, (QueueFull, QueueTimeout)):
        return "busy"
    msg = str(err)
    if _CTX.search(msg):
        return "context_overflow"
    k = kind or getattr(err, "kind", None)
    if k in ("memory", "busy"):
        return "busy"
    if k in ("not_found", "blocked"):
        return "unavailable"
    if k in ("auth", "unsupported"):
        return "permanent"
    if k in ("unreachable", "load_failed", "timeout"):
        return "transient"
    if _BUSY.search(msg):
        return "busy"
    m = _STATUS.search(msg)
    if m:
        code = int(m.group(1))
        if code in (401, 403):
            return "permanent"
        if code == 404:
            return "unavailable"
        if code in (408, 409, 425, 429):
            return "busy"
        if code >= 500:
            return "transient"
        if 400 <= code < 500:
            return "permanent"
    if _TRANSIENT.search(msg):
        return "transient"
    return "transient"


@dataclass
class _Plan:
    model_pk: str
    real_id: str
    label: str
    backend_id: str
    backend_kind: str
    adapter: object
    caps: ModelCaps
    exclusive: bool
    want_ctx: int | None
    engine_id: str
    queue: dict


class _Refused(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind, self.message = kind, message


def _schema_of(response_format: dict | None) -> dict | None:
    if not isinstance(response_format, dict):
        return None
    if response_format.get("type") == "json_schema":
        js = response_format.get("json_schema") or {}
        return js.get("schema") if isinstance(js.get("schema"), dict) else {"type": "object"}
    if response_format.get("type") == "json_object":
        return {"type": "object"}
    return None


def _merge_system(messages: list[dict], extra: str) -> list[dict]:
    """One leading system message (several chat templates accept only one), with `extra` appended."""
    out = [dict(m) for m in messages]
    if out and out[0].get("role") == "system":
        out[0]["content"] = (str(out[0].get("content") or "") + "\n\n" + extra).strip()
        return out
    return [{"role": "system", "content": extra}] + out


def to_json_protocol(messages: list[dict], tools: list[dict]) -> list[dict]:
    """OpenAI tool-calling history -> plain chat for a model without native tools: assistant tool calls become JSON actions,
    tool results become user turns, consecutive turns of one role are merged (strict-alternation templates)."""
    names: dict[str, str] = {}
    conv: list[dict] = []
    for m in messages:
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            acts = []
            for c in m["tool_calls"]:
                fn = c.get("function") or {}
                names[c.get("id") or ""] = fn.get("name") or ""
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except ValueError:
                    args = {}
                acts.append({"tool": fn.get("name"), "args": args})
            conv.append({"role": "assistant", "content": json.dumps(acts[0] if len(acts) == 1 else {"tool_calls": acts},
                                                                    ensure_ascii=False)})
        elif role == "assistant":
            conv.append({"role": "assistant", "content": json.dumps({"final": m.get("content") or ""}, ensure_ascii=False)})
        elif role == "tool":
            nm = names.get(m.get("tool_call_id") or "", "") or "the tool"
            conv.append({"role": "user", "content": f"Tool result for {nm} (call {m.get('tool_call_id') or '?'}):\n"
                                                    f"{m.get('content') or ''}"})
        else:
            conv.append({"role": role, "content": m.get("content")})
    merged: list[dict] = []
    for m in conv:
        if merged and merged[-1]["role"] == m["role"] and m["role"] in ("user", "assistant") \
                and isinstance(m["content"], str) and isinstance(merged[-1]["content"], str):
            merged[-1] = {"role": m["role"], "content": merged[-1]["content"] + "\n\n" + m["content"]}
        else:
            merged.append(m)
    return _merge_system(merged, proto.json_protocol_prompt(tools))


def _parse_json_answer(text: str) -> tuple[object, str]:
    s = proto._strip_noise(text)
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s.strip())
    try:
        return json.loads(s), ""
    except ValueError:
        pass
    m = re.search(r"[\[{].*[\]}]", s, re.S)
    if m:
        try:
            return json.loads(m.group(0)), ""
        except ValueError as e:
            return None, f"invalid JSON ({str(e)[:80]})"
    return None, "no JSON value found"


class RouterModelClient:
    """contracts.ModelClient for every catalogue chat model (llama.cpp router, Yaob, OpenAI-compatible, ...)."""

    def __init__(self, st):
        self.st = st

    # ---- preparation (sync DB reads) -------------------------------------------------------------------------------
    def _prepare(self, model_id: str, user_id: str) -> _Plan:
        st = self.st
        from .. import lifecycle_svc, services
        with st.db.session() as s:
            m = s.get(Model, model_id)
            b = s.get(Backend, m.backend_id) if m else None
            if m is None or b is None:
                raise _Refused("unavailable", "This model does not exist (any more).")
            label_user = "Work"
            if user_id:
                u = s.get(User, user_id)
                if u is None:
                    raise _Refused("permanent", "Unknown person.")
                p = services.load_principal(s, u)
                ok, why = services.model_access(s, p, m, b, st, "work")
                if not ok:
                    raise _Refused("permanent", why or "You may not use this model.")
                label_user = u.display_name or "Work"
            if not m.available or not b.enabled:
                raise _Refused("unavailable", "This model is not available right now.")
            # A runtime that did not answer the registry's last look is NOT refused here: the adapter tries, and its own
            # error says what is wrong (unreachable -> transient, not listed -> unavailable, blocked -> unavailable).
            info = modelcaps.info_for(st, s, model_id)
            def g(key: str, default):
                try:
                    v = st.settings.deployment(s, key)
                except KeyError:
                    return default
                return default if v is None else v
            ad = adapter_for(b, st)
            exclusive = bool(ad.manifest.exclusive_chat_model and lifecycle_svc.kind_of(m) == "llm")
            queue = {"backend_limit": int((b.options or {}).get("max_concurrency") or g("queue.backend_concurrency", 2) or 2),
                     "user_limit": int(g("queue.user_slots_per_backend", 1) or 1),
                     "max_wait": max(600.0, float(g("queue.wait_timeout_seconds", 600) or 600)), "user_label": label_user}
            return _Plan(m.id, m.real_id, m.alias, b.id, b.adapter, ad, info.caps, exclusive,
                         lifecycle_svc.want_ctx(m, {}), lifecycle_svc.engine_id(m.real_id), queue)

    def _backend_of(self, model_id: str) -> str | None:
        with self.st.db.session() as s:
            m = s.get(Model, model_id)
            return m.backend_id if m else None

    # ---- the stream --------------------------------------------------------------------------------------------------
    async def stream(self, *, model_id: str, messages: list[dict], tools: list[dict] | None = None,
                     response_format: dict | None = None, max_tokens: int | None = None, temperature: float | None = None,
                     reasoning: str | None = None, user_id: str = "", label: str = "", rank: int = 400,
                     cancel: asyncio.Event | None = None) -> AsyncIterator[LLMEvent]:
        st = self.st
        cancel = cancel or asyncio.Event()
        bid = self._backend_of(model_id)
        if bid:
            hit = modelcaps._cache(st).get(bid)
            if hit is None or time.monotonic() - hit.at >= modelcaps.RESIDENCY_TTL:
                await modelcaps.refresh_residency(st, bid)  # keep the sync registry call below off the network
        try:
            plan = self._prepare(model_id, user_id)
        except _Refused as r:
            yield LLMEvent("error", text=r.message, error_kind=r.kind)
            return
        caps = plan.caps
        mode = None
        if tools:
            if caps.tools == "none":
                yield LLMEvent("error", text="This model has no measured tool use, so tools cannot be offered to it. "
                                             "Choose a model marked as tool capable.", error_kind="permanent")
                return
            mode = caps.tools  # "native" | "json"
        index = proto.tool_index(tools)
        schema = _schema_of(response_format)
        params: dict = {"max_tokens": int(max_tokens or min(4096, max(256, (caps.context or 8192) // 4)))}
        if temperature is not None:
            params["temperature"] = temperature
        if reasoning is not None:
            r = str(reasoning).strip().lower()
            if r in ("off", "none", "false", "0", "no"):
                params["thinking"] = False
            elif r in EFFORTS:
                params["thinking"] = True
                levels = list(caps.reasoning_levels or [])
                if not levels or r in levels or not (set(levels) <= {"on", "off"}):
                    params["reasoning_effort"] = r
            elif r in ("on", "true", "1", "yes"):
                params["thinking"] = True
        msgs = list(messages)
        if mode == "native":
            params.update(tools=tools, tools_gate="registry", tool_deltas=True)
        elif mode == "json":
            msgs = to_json_protocol(messages, tools or [])
        if response_format:
            if plan.backend_kind in ("llamacpp", "openai_compat") and not tools:
                params["response_format"] = response_format  # a server-side grammar; never together with tools (it would forbid calls)
            if schema is not None and "response_format" not in params:
                hint = ('When you give your final answer, the value of "final" must be one JSON value that matches this JSON '
                        "schema:\n" if mode == "json" else
                        "When you answer (rather than call a tool), reply with one JSON value that matches this JSON schema, and "
                        "nothing else:\n" if tools else "Answer with one JSON value matching this JSON schema, and nothing else:\n")
                msgs = _merge_system(msgs, hint + json.dumps(schema, ensure_ascii=False))
        buffered = mode == "json" or schema is not None

        try:
            ticket = st.scheduler.submit(backend_id=plan.backend_id, user_id=user_id or "work2", rank=rank, kind="agent",
                                         label=label or plan.label, user_label=plan.queue["user_label"],
                                         backend_limit=plan.queue["backend_limit"], user_limit=plan.queue["user_limit"],
                                         max_wait=plan.queue["max_wait"], max_depth=500, model_id=plan.model_pk,
                                         exclusive=plan.exclusive, model_limit=max(1, caps.parallel or 1))
        except QueueError as e:
            yield LLMEvent("error", text=QUEUE_TEXT.get(getattr(e, "code", ""), str(e)), error_kind=classify(e))
            return
        usage_in = usage_out = 0
        have_usage = False
        t_start = time.monotonic()
        ttft = None
        try:
            # ---- wait for a slot (cancellable) ----
            if ticket.state == "waiting":
                cw = asyncio.ensure_future(cancel.wait())
                updates = ticket.updates()
                nxt = None
                try:
                    while True:
                        nxt = asyncio.ensure_future(updates.__anext__())
                        nxt.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
                        done, _ = await asyncio.wait({nxt, cw}, return_when=asyncio.FIRST_COMPLETED)
                        if nxt not in done:
                            nxt.cancel()
                            with contextlib.suppress(BaseException):
                                await nxt
                            yield LLMEvent("done", finish_reason="cancelled")
                            return
                        try:
                            w = nxt.result()
                        except StopAsyncIteration:
                            break
                        yield LLMEvent("status", text=f"Waiting for a free model slot (position {w.get('position')})")
                finally:
                    cw.cancel()
                    if nxt is not None and not nxt.done():
                        nxt.cancel()
                        with contextlib.suppress(BaseException):
                            await nxt
                    with contextlib.suppress(BaseException):
                        await updates.aclose()
            if plan.exclusive:  # an engine with one chat model slot: never switch it under another client's reply
                from .. import lifecycle_svc
                cw = asyncio.ensure_future(cancel.wait())
                slot_gen = lifecycle_svc.wait_for_chat_slot(plan.adapter, plan.engine_id, plan.want_ctx,
                                                            time.monotonic() + plan.queue["max_wait"])
                nxt = None
                try:
                    while True:
                        nxt = asyncio.ensure_future(slot_gen.__anext__())
                        nxt.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
                        done, _ = await asyncio.wait({nxt, cw}, return_when=asyncio.FIRST_COMPLETED)
                        if nxt not in done:
                            nxt.cancel()
                            with contextlib.suppress(BaseException):
                                await nxt
                            yield LLMEvent("done", finish_reason="cancelled")
                            return
                        try:
                            nxt.result()
                        except StopAsyncIteration:
                            break
                        if cancel.is_set():
                            yield LLMEvent("done", finish_reason="cancelled")
                            return
                except TimeoutError:
                    yield LLMEvent("error", text="The engine stayed busy with another client's reply.", error_kind="busy")
                    return
                except AdapterError:
                    pass  # the call itself reports the engine's state
                finally:
                    cw.cancel()
                    if nxt is not None and not nxt.done():
                        nxt.cancel()
                        with contextlib.suppress(BaseException):
                            await nxt
                    with contextlib.suppress(BaseException):
                        await slot_gen.aclose()
            # ---- one call, plus at most one repair turn ----
            for attempt in range(2):
                out = {"text": [], "reasoning": [], "calls": [], "finish": None, "error": None}
                inner = self._call(plan, msgs, params, cancel, ticket, live=not buffered, out=out)
                try:
                    async for ev in inner:
                        yield ev
                finally:
                    with contextlib.suppress(Exception):
                        await inner.aclose()  # the caller may stop early: close the HTTP stream now, not at GC
                if ttft is None and out.get("first_at"):
                    ttft = round(out["first_at"] - out["started_at"], 3)  # first token after the call started (not queue time)
                if out.get("usage"):
                    have_usage = True
                    usage_in += int(out["usage"].get("prompt_tokens") or 0)
                    usage_out += int(out["usage"].get("completion_tokens") or 0)
                # the speed of the reply: only when this one call wrote all of it (attempt 0); a repair turn has no single speed
                speed = generation_speed(timings=out.get("timings"), completion_tokens=(out.get("usage") or {}).get("completion_tokens"),
                                         first_at=out.get("first_at"), last_at=out.get("last_at"), calls=attempt + 1)
                if out["error"] is not None:
                    yield out["error"]
                    return
                if out.get("cancelled"):
                    yield LLMEvent("done", finish_reason="cancelled")
                    return
                text = "".join(out["text"])
                if mode == "json":
                    act, why = proto.parse_json_action(text)
                    calls = final = None
                    if act is not None:
                        calls, final, why = proto.check_action(act, index)
                    answer = None
                    if not why and not calls:
                        answer = final if isinstance(final, str) else json.dumps(final, ensure_ascii=False)
                        if schema is not None:  # the final answer must also match the requested schema
                            val, why = (final, "") if not isinstance(final, str) else _parse_json_answer(final)
                            why = why or proto.validate(schema, val) or ""
                            if why:
                                why = f'the "final" value does not match the requested JSON schema: {why}'
                            else:
                                answer = json.dumps(val, ensure_ascii=False)
                    if not why:
                        if calls:
                            for name, args in calls:
                                yield LLMEvent("tool_call", tool_call={"id": "jc_" + uuid.uuid4().hex[:12], "name": name,
                                                                       "arguments": json.dumps(args, ensure_ascii=False)})
                        else:
                            yield LLMEvent("text", text=answer)
                        yield _usage_event(have_usage, usage_in, usage_out, t_start, ttft, attempt, speed)
                        yield LLMEvent("done", finish_reason="tool_calls" if calls else "stop")
                        return
                    if attempt == 0:
                        msgs = msgs + [{"role": "assistant", "content": text},
                                       {"role": "user", "content": proto.repair_message(why)}]
                        continue
                    yield LLMEvent("error", text=f"The model did not follow the tool protocol: {why}", error_kind="bad_output")
                    return
                # native tools / plain text
                if not out["calls"] and index and schema is None:
                    rescued, cleaned_text = proto.rescue_tool_calls(text, index)
                    if rescued:
                        out["calls"] = rescued
                        out["rescued_clean_text"] = cleaned_text
                if out["calls"]:
                    for c in out["calls"]:
                        args, why = proto.check_call(index, c.get("name"), c.get("arguments"))
                        tc = {"id": c.get("id") or f"call_{uuid.uuid4().hex[:10]}", "name": c.get("name") or "",
                              "arguments": c.get("arguments") or "{}"}
                        if why:
                            tc["error"] = why
                        elif not _is_json(tc["arguments"]):
                            tc["arguments"] = json.dumps(args, ensure_ascii=False)  # repaired (closed brackets)
                        if "rescued_clean_text" in out:
                            tc["rescued_clean_text"] = out["rescued_clean_text"]
                        yield LLMEvent("tool_call", tool_call=tc)
                    yield _usage_event(have_usage, usage_in, usage_out, t_start, ttft, attempt, speed)
                    yield LLMEvent("done", finish_reason="tool_calls")
                    return
                if schema is not None:
                    val, why = _parse_json_answer(text)
                    if not why:
                        why = proto.validate(schema, val) or ""
                    if why and attempt == 0:
                        msgs = msgs + [{"role": "assistant", "content": text},
                                       {"role": "user", "content": f"Your answer could not be used: {why}. Reply again with only "
                                                                   "one JSON value that matches the schema."}]
                        continue
                    if why:
                        yield LLMEvent("error", text=f"The model's answer does not match the requested schema: {why}",
                                       error_kind="bad_output")
                        return
                    yield LLMEvent("text", text=json.dumps(val, ensure_ascii=False))
                yield _usage_event(have_usage, usage_in, usage_out, t_start, ttft, attempt, speed)
                yield LLMEvent("done", finish_reason=out["finish"] or "stop")
                return
        except QueueCancelled:
            yield LLMEvent("done", finish_reason="cancelled") if cancel.is_set() else \
                LLMEvent("error", text="The request was removed from the queue.", error_kind="busy")
        except QueueError as e:
            yield LLMEvent("error", text=QUEUE_TEXT.get(getattr(e, "code", ""), str(e) or "The model queue did not take this call."),
                           error_kind=classify(e))
        finally:
            if ticket.state == "running":
                ticket.release()
            elif ticket.state == "waiting":
                ticket.cancel("client")

    async def _call(self, plan: _Plan, msgs: list[dict], params: dict, cancel: asyncio.Event, ticket, *, live: bool,
                    out: dict) -> AsyncIterator[LLMEvent]:
        """One adapter stream, raced against `cancel` and the operator's abort. Fills `out`; yields live events."""
        out["started_at"] = time.monotonic()
        splitter = proto.ThinkSplitter()
        agen = plan.adapter.chat_stream(plan.real_id, msgs, params)
        cw = asyncio.ensure_future(cancel.wait())
        aw = asyncio.ensure_future(ticket.abort.wait())
        nxt = None
        try:
            while True:
                nxt = asyncio.ensure_future(agen.__anext__())
                nxt.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
                done, _ = await asyncio.wait({nxt, cw, aw}, return_when=asyncio.FIRST_COMPLETED)
                if nxt not in done:
                    nxt.cancel()
                    with contextlib.suppress(BaseException):
                        await nxt
                    if aw in done and not cancel.is_set():
                        out["error"] = LLMEvent("error", text="An administrator stopped this request.", error_kind="permanent")
                    else:
                        out["cancelled"] = True
                    return
                try:
                    ev = nxt.result()
                except StopAsyncIteration:
                    break
                except AdapterError as e:
                    out["error"] = LLMEvent("error", text=str(e)[:400], error_kind=classify(e))
                    return
                t = ev.get("type")
                if t == "delta":
                    if "first_at" not in out and (ev.get("content") or ev.get("reasoning")):
                        out["first_at"] = time.monotonic()
                    if ev.get("content") or ev.get("reasoning"):
                        out["last_at"] = time.monotonic()
                    if ev.get("reasoning"):
                        out["reasoning"].append(ev["reasoning"])
                        yield LLMEvent("reasoning", text=ev["reasoning"])
                    if ev.get("content"):
                        vis, rsn = splitter.feed(ev["content"])
                        if rsn:
                            out["reasoning"].append(rsn)
                            yield LLMEvent("reasoning", text=rsn)
                        if vis:
                            out["text"].append(vis)
                            if live:
                                yield LLMEvent("text", text=vis)
                            elif not out.get("said"):   # held back until it is checked: say that something is being written
                                out["said"] = True
                                yield LLMEvent("status", text="Writing its next step")
                elif t == "tool_delta":
                    out.setdefault("first_at", time.monotonic())
                    out["last_at"] = time.monotonic()
                    yield LLMEvent("tool_delta", text=ev.get("text") or "", tool_call={"index": ev.get("index", 0),
                                                                                       "name": ev.get("name") or ""})
                elif t == "tool_calls":
                    out["calls"].extend(ev.get("calls") or [])
                elif t == "status":
                    state = ev.get("state")
                    text = (f"Loading {plan.label} ({ev.get('elapsed', 0)} s)" if state == "loading"
                            else str(state or "working").replace("_", " "))
                    yield LLMEvent("status", text=text)
                elif t == "done":
                    out["finish"], out["usage"] = ev.get("finish_reason"), ev.get("usage")
                    out["timings"] = ev.get("timings")  # the server's own speed figures for this call, when it sends them
            vis_rem, rsn_rem = splitter.finish()
            if rsn_rem:
                out["reasoning"].append(rsn_rem)
                yield LLMEvent("reasoning", text=rsn_rem)
            if vis_rem:
                out["text"].append(vis_rem)
                if live:
                    yield LLMEvent("text", text=vis_rem)
        except httpx.HTTPError as e:  # a transport error that escaped the adapter
            out["error"] = LLMEvent("error", text=f"The model service stopped answering: {str(e)[:200]}", error_kind="transient")
        except Exception as e:  # noqa: BLE001  (an adapter bug must end this call with an error event, not crash the agent)
            log.exception("work2 model call failed")
            out["error"] = LLMEvent("error", text=f"The model call failed ({type(e).__name__}).", error_kind="permanent")
        finally:
            cw.cancel()
            aw.cancel()
            if nxt is not None and not nxt.done():
                nxt.cancel()
                with contextlib.suppress(BaseException):
                    await nxt
            with contextlib.suppress(BaseException):
                await agen.aclose()
            with contextlib.suppress(Exception):
                await agen.aclose()


QUEUE_TEXT = {"queue_full": "The model queue is full. Try again shortly.",
              "queue_timeout": "No model slot became free in time."}


def _is_json(s: str) -> bool:
    try:
        json.loads(s)
        return True
    except (TypeError, ValueError):
        return False


def _usage_event(have: bool, pin: int, pout: int, t0: float, ttft: float | None, attempt: int,
                 speed: tuple[float, str] | None = None) -> LLMEvent:
    """`seconds` runs from the start of the call (queue and model loading included: budgets use it). The speed of the reply
    is only `speed` (speed.generation_speed): it never comes from `seconds`."""
    secs = round(time.monotonic() - t0, 3)
    u = {"prompt_tokens": pin if have else None, "completion_tokens": pout if have else None, "seconds": secs,
         "ttft_s": ttft, "attempts": attempt + 1, **speed_fields(speed)}
    return LLMEvent("usage", usage=u)


def get_client(st) -> ModelClient:
    """The process-wide client (one per AppState)."""
    c = st.__dict__.get("work2_model_client")
    if c is None:
        c = st.__dict__["work2_model_client"] = RouterModelClient(st)
    return c
