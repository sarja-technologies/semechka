"""Model protocol helpers for Semechka Work, standard library only (workstream "models").

Shared by `semechka.work.llm` (the ModelClient), `semechka.work.modelcaps` (probe) and `scripts/spark/work2_probe.py`, which runs on
the Spark and loads THIS FILE BY PATH: so nothing here imports Semechka or anything outside the standard library.

Contents:
  * validate(schema, value)        a JSON-schema subset validator (no third-party jsonschema in Semechka's dependencies);
  * the JSON-action fallback protocol for models without native tool calling: json_protocol_prompt(), parse_json_action(),
    check_action();
  * fingerprint(): what a cached probe result is valid for (router id + configured window + slots + server build);
  * the capability probe battery (run_battery), talking to a model through one injected coroutine, so the same prompts and
    scoring run through Semechka's adapters and through the stand-alone Spark script.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from typing import Any, Awaitable, Callable

BATTERY_VERSION = 2  # 2: "overlapped" compares the two concurrent requests with each other (1 compared wall time with their sum)

# =========================================================================================================================
# JSON-schema subset
# =========================================================================================================================

_TYPES: dict[str, Callable[[Any], bool]] = {
    "string": lambda v: isinstance(v, str),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "integer": lambda v: (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, float) and v.is_integer()),
    "boolean": lambda v: isinstance(v, bool),
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "null": lambda v: v is None,
}


def validate(schema: Any, value: Any, path: str = "$") -> str | None:
    """None when `value` satisfies `schema`, else a short reason a model can act on ("$.city: expected string").

    Supported: type (one or a list), enum, const, properties, required, additionalProperties (bool or schema), items,
    minItems/maxItems, minLength/maxLength, minimum/maximum, pattern, anyOf/oneOf/allOf. Unknown keywords are ignored (a schema
    that uses them is validated less strictly, never more)."""
    if schema is True or schema is None or schema == {}:
        return None
    if schema is False:
        return f"{path}: no value is allowed here"
    if not isinstance(schema, dict):
        return None
    t = schema.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
        if not any(_TYPES.get(x, lambda v: True)(value) for x in types):
            return f"{path}: expected {' or '.join(map(str, types))}, got {_kind(value)}"
    if "enum" in schema and value not in schema["enum"]:
        return f"{path}: must be one of {json.dumps(schema['enum'])[:120]}"
    if "const" in schema and value != schema["const"]:
        return f"{path}: must be {json.dumps(schema['const'])[:60]}"
    for key in ("allOf",):
        for sub in schema.get(key) or []:
            why = validate(sub, value, path)
            if why:
                return why
    if schema.get("anyOf") or schema.get("oneOf"):
        subs = schema.get("anyOf") or schema.get("oneOf")
        reasons = [validate(sub, value, path) for sub in subs]
        if all(reasons):
            return reasons[0]
    if isinstance(value, dict):
        props = schema.get("properties") or {}
        for req in schema.get("required") or []:
            if req not in value:
                return f"{path}: missing required property '{req}'"
        extra = schema.get("additionalProperties", True)
        for k, v in value.items():
            if k in props:
                why = validate(props[k], v, f"{path}.{k}")
                if why:
                    return why
            elif extra is False:
                return f"{path}: unexpected property '{k}'"
            elif isinstance(extra, dict):
                why = validate(extra, v, f"{path}.{k}")
                if why:
                    return why
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            return f"{path}: needs at least {schema['minItems']} items"
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            return f"{path}: allows at most {schema['maxItems']} items"
        if isinstance(schema.get("items"), dict):
            for i, v in enumerate(value):
                why = validate(schema["items"], v, f"{path}[{i}]")
                if why:
                    return why
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            return f"{path}: shorter than {schema['minLength']} characters"
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            return f"{path}: longer than {schema['maxLength']} characters"
        if isinstance(schema.get("pattern"), str):
            try:
                if not re.search(schema["pattern"], value):
                    return f"{path}: does not match the pattern {schema['pattern'][:60]}"
            except re.error:
                pass
    if _TYPES["number"](value):
        if "minimum" in schema and value < schema["minimum"]:
            return f"{path}: below the minimum {schema['minimum']}"
        if "maximum" in schema and value > schema["maximum"]:
            return f"{path}: above the maximum {schema['maximum']}"
    return None


def _kind(v: Any) -> str:
    for name in ("null", "boolean", "integer", "number", "string", "array", "object"):
        if _TYPES[name](v):
            return name
    return type(v).__name__


# =========================================================================================================================
# Tool schemas -> lookups
# =========================================================================================================================

def tool_index(tools: list[dict] | None) -> dict[str, dict]:
    """name -> parameters schema, from OpenAI function tool schemas ({"type":"function","function":{name, parameters}})."""
    out: dict[str, dict] = {}
    for t in tools or []:
        fn = t.get("function") if isinstance(t, dict) and isinstance(t.get("function"), dict) else t
        if isinstance(fn, dict) and isinstance(fn.get("name"), str):
            out[fn["name"]] = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {"type": "object"}
    return out


def check_call(index: dict[str, dict], name: Any, arguments: Any) -> tuple[dict | None, str]:
    """(parsed arguments, "") for a valid call, else (None, reason for the model). `arguments` is a JSON string or an object."""
    if not isinstance(name, str) or name not in index:
        known = ", ".join(sorted(index)) or "none"
        return None, f"unknown tool {json.dumps(name)[:60]}; the available tools are: {known}"
    if isinstance(arguments, str):
        raw = arguments.strip() or "{}"
        try:
            args = json.loads(raw)
        except ValueError:
            fixed = _close_open_brackets(raw)
            try:
                args = json.loads(fixed) if fixed else None
            except ValueError:
                args = None
            if args is None:
                return None, f"the arguments of {name} are not valid JSON"
    elif arguments is None:
        args = {}
    else:
        args = arguments
    if not isinstance(args, dict):
        return None, f"the arguments of {name} must be a JSON object"
    why = validate(index[name], args, "$")
    if why:
        return None, f"invalid arguments for {name}: {why}"
    return args, ""


# =========================================================================================================================
# JSON-action fallback protocol (models without native tool calling)
# =========================================================================================================================

def json_protocol_prompt(tools: list[dict]) -> str:
    """System-prompt section that turns OpenAI tool schemas into a strict JSON-action protocol."""
    lines = []
    for t in tools or []:
        fn = t.get("function") if isinstance(t.get("function"), dict) else t
        lines.append(json.dumps({"name": fn.get("name"), "description": (fn.get("description") or "")[:600],
                                 "parameters": fn.get("parameters") or {"type": "object"}}, ensure_ascii=False))
    return (
        "You can use tools. Available tools (JSON schema of each tool's arguments):\n" + "\n".join(lines) + "\n\n"
        "Reply with exactly ONE JSON object and nothing else: no markdown fences, no text before or after it.\n"
        'To use one tool:        {"tool": "<tool name>", "args": {<arguments>}}\n'
        'To use several at once: {"tool_calls": [{"tool": "<name>", "args": {...}}, {"tool": "<name>", "args": {...}}]}\n'
        'To give your answer:    {"final": "<your complete answer for the user>"}\n'
        "The arguments must match the tool's schema exactly. After a tool call you receive its result in the next message.")


def _strip_noise(text: str) -> str:
    return strip_thinking(text).strip()


_THINK_PAIRS: tuple[tuple[str, str], ...] = (
    ("<think>", "</think>"),
    ("<thinking>", "</thinking>"),
    ("<seed:think>", "</seed:think>"),
    ("<|thought|>", "</|thought|>"),
)
_MAX_TAG = max(max(len(o), len(c)) for o, c in _THINK_PAIRS)


def strip_thinking(text: str) -> str:
    """Remove private chain-of-thought blocks (<think>...</think>, unclosed <think>..., or leading ... </think>) from text."""
    s = text or ""
    for op, cl in _THINK_PAIRS:
        s = re.sub(re.escape(op) + r".*?" + re.escape(cl), "", s, flags=re.DOTALL | re.IGNORECASE)
        low = s.lower()
        cl_pos, op_pos = low.find(cl.lower()), low.find(op.lower())
        if cl_pos >= 0 and (op_pos < 0 or cl_pos < op_pos):
            s = re.sub(r"^.*?" + re.escape(cl), "", s, count=1, flags=re.DOTALL | re.IGNORECASE)
        if op.lower() in s.lower():
            s = re.sub(re.escape(op) + r".*$", "", s, flags=re.DOTALL | re.IGNORECASE)
    return s


class ThinkSplitter:
    """Stateful streaming splitter separating inline <think>...</think> blocks from user-facing text deltas."""
    __slots__ = ("_buf", "_close")

    def __init__(self) -> None:
        self._buf = ""
        self._close = ""

    def feed(self, chunk: str) -> tuple[str, str]:
        """Consume `chunk` and return (visible_text, reasoning_text)."""
        if not chunk:
            return "", ""
        self._buf += chunk
        vis: list[str] = []
        rsn: list[str] = []
        while self._buf:
            low = self._buf.lower()
            if self._close:
                idx = low.find(self._close)
                if idx >= 0:
                    rsn.append(self._buf[:idx])
                    self._buf = self._buf[idx + len(self._close):]
                    self._close = ""
                    continue
                keep = self._partial_suffix(low, (self._close,))
                cut = len(self._buf) - keep
                if cut > 0:
                    rsn.append(self._buf[:cut])
                    self._buf = self._buf[cut:]
                break
            hit_pos = -1
            hit_op = hit_cl = ""
            for op, cl in _THINK_PAIRS:
                p = low.find(op)
                if p >= 0 and (hit_pos < 0 or p < hit_pos):
                    hit_pos, hit_op, hit_cl = p, op, cl
            if hit_pos >= 0:
                if hit_pos > 0:
                    vis.append(self._buf[:hit_pos])
                self._buf = self._buf[hit_pos + len(hit_op):]
                self._close = hit_cl
                continue
            # Also handle unprefixed leading reasoning closed by </think>
            orphan_pos = -1
            orphan_cl = ""
            for _op, cl in _THINK_PAIRS:
                p = low.find(cl)
                if p >= 0 and (orphan_pos < 0 or p < orphan_pos):
                    orphan_pos, orphan_cl = p, cl
            if orphan_pos >= 0 and not vis:
                rsn.append(self._buf[:orphan_pos])
                self._buf = self._buf[orphan_pos + len(orphan_cl):]
                continue
            keep = self._partial_suffix(low, tuple(op for op, _ in _THINK_PAIRS))
            cut = len(self._buf) - keep
            if cut > 0:
                vis.append(self._buf[:cut])
                self._buf = self._buf[cut:]
            break
        return "".join(vis), "".join(rsn)

    def finish(self) -> tuple[str, str]:
        rem, in_think = self._buf, bool(self._close)
        self._buf = ""
        self._close = ""
        if not rem:
            return "", ""
        return ("", rem) if in_think else (rem, "")

    @staticmethod
    def _partial_suffix(low: str, tags: tuple[str, ...]) -> int:
        best = 0
        limit = min(len(low), _MAX_TAG - 1)
        for k in range(1, limit + 1):
            tail = low[-k:]
            if any(t.startswith(tail) for t in tags):
                best = k
        return best


def rescue_tool_calls(text: str, index: dict[str, dict]) -> tuple[list[dict], str]:
    """Rescue structured tool calls emitted as <tool_call>{...}</tool_call> or standalone JSON in `text` when a native-tool
    model writes raw tool JSON instead of structured `tool_calls`. Returns (calls, cleaned_text)."""
    if not text or not index:
        return [], text
    s = strip_thinking(text)
    calls: list[dict] = []
    # 1. Explicit <tool_call>...</tool_call> tags (Qwen / Hermes / Mistral convention)
    tag_re = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.DOTALL | re.IGNORECASE)
    matches = list(tag_re.finditer(s))
    if matches:
        cleaned = s
        for i, m in enumerate(matches[:16]):
            try:
                obj = json.loads(m.group(1))
            except ValueError:
                fixed = _close_open_brackets(m.group(1).strip())
                try:
                    obj = json.loads(fixed) if fixed else None
                except ValueError:
                    obj = None
            if not isinstance(obj, dict):
                continue
            name = obj.get("name") or obj.get("tool")
            raw_args = obj.get("arguments", obj.get("args", obj.get("parameters", {})))
            args, why = check_call(index, name, raw_args)
            if not why and isinstance(name, str) and args is not None:
                calls.append({"id": f"rescued_{i}", "name": name, "arguments": json.dumps(args, ensure_ascii=False)})
        if calls:
            cleaned = tag_re.sub("", cleaned).strip()
            return calls, cleaned

    # 2. Whole-message (or trailing fenced) JSON tool call object
    stripped = s.strip()
    fenced = re.fullmatch(r"(.*?)(?:```(?:json)?\s*(\{.*\})\s*```)\s*", stripped, flags=re.DOTALL)
    cand = fenced.group(2).strip() if fenced else (stripped if stripped.startswith("{") else "")
    prefix = fenced.group(1).strip() if fenced else ""
    if cand:
        try:
            obj = json.loads(cand)
        except ValueError:
            fixed = _close_open_brackets(cand)
            try:
                obj = json.loads(fixed) if fixed else None
            except ValueError:
                obj = None
        if isinstance(obj, dict):
            raw_list = obj.get("tool_calls") if isinstance(obj.get("tool_calls"), list) else [obj]
            parsed: list[dict] = []
            ok_all = bool(raw_list)
            for i, item in enumerate(raw_list[:16]):
                if not isinstance(item, dict):
                    ok_all = False
                    break
                fn = item.get("function") if isinstance(item.get("function"), dict) else item
                name = fn.get("name") or fn.get("tool")
                raw_args = fn.get("arguments", fn.get("args", fn.get("parameters", {})))
                args, why = check_call(index, name, raw_args)
                if why or not isinstance(name, str) or args is None:
                    ok_all = False
                    break
                parsed.append({"id": f"rescued_{i}", "name": name, "arguments": json.dumps(args, ensure_ascii=False)})
            if ok_all and parsed:
                return parsed, prefix
    return [], s


def _close_open_brackets(s: str) -> str | None:
    """Close the brackets of a JSON object that was cut off (common when a small model stops early). None if not repairable."""
    stack: list[str] = []
    in_str = esc = False
    for ch in s:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and (not stack or stack.pop() != ch):
            return None
    if in_str or not stack or len(stack) > 4:
        return None
    return s + "".join(reversed(stack))


def parse_json_action(text: str) -> tuple[dict | None, str]:
    """-> (action, why_not). Tolerant: strips <think> blocks and markdown fences, takes the first JSON object that has a
    "tool", "tool_calls" or "final" key, closes brackets of a truncated object. `why_not` is written for the model."""
    s = _strip_noise(text)
    s = re.sub(r"```(?:json)?", "", s)
    dec = json.JSONDecoder()
    why = "no JSON object found"
    for i, ch in enumerate(s):
        if ch != "{":
            continue
        try:
            obj, _ = dec.raw_decode(s[i:])
        except ValueError as e:
            why = f"invalid JSON ({str(e)[:80]})"
            fixed = _close_open_brackets(s[i:].rstrip())
            if fixed is None:
                continue
            try:
                obj = json.loads(fixed)
            except ValueError:
                continue
        if isinstance(obj, dict) and ("tool" in obj or "tool_calls" in obj or "final" in obj):
            return obj, ""
        why = 'the JSON object has none of the keys "tool", "tool_calls" or "final"'
    return None, why


def check_action(action: dict, index: dict[str, dict]) -> tuple[list[tuple[str, dict]] | None, Any, str]:
    """Validate a parsed action against the tools. -> (calls [(name, args)], final, why_not); exactly one of calls/final is set
    when why_not is empty."""
    if "final" in action and "tool" not in action and "tool_calls" not in action:
        f = action["final"]
        if isinstance(f, (str, dict, list)) and f != "":
            return None, f, ""
        return None, None, 'the "final" value must be your answer as text'
    raw = action.get("tool_calls") if isinstance(action.get("tool_calls"), list) else [action]
    if not raw:
        return None, None, '"tool_calls" is empty'
    calls = []
    for c in raw[:16]:
        if not isinstance(c, dict):
            return None, None, "each entry of tool_calls must be an object"
        name = c.get("tool") if "tool" in c else c.get("name")
        args, why = check_call(index, name, c.get("args", c.get("arguments", {})))
        if why:
            return None, None, why
        calls.append((name, args))
    return calls, None, ""


def repair_message(why: str) -> str:
    return (f"Your last reply could not be used: {why}. Reply again with exactly ONE JSON object following the protocol "
            '({"tool": ..., "args": {...}}, {"tool_calls": [...]} or {"final": "..."}), nothing else.')


# =========================================================================================================================
# Probe cache key
# =========================================================================================================================

def fingerprint(real_id: str, ctx_size: int | None, parallel: int | None, build: str | None) -> str:
    """What a probe result is valid for. A change of the window, the slot count or the server build invalidates it."""
    raw = json.dumps({"id": real_id, "ctx": int(ctx_size or 0), "parallel": int(parallel or 0), "build": build or ""},
                     sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


# =========================================================================================================================
# Probe battery
# =========================================================================================================================
# chat(messages, *, tools=None, tool_choice=None, response_format=None, max_tokens=..., thinking=None, parallel_tool_calls=None)
#   -> {"content", "reasoning", "tool_calls": [{"id","name","arguments"}], "finish_reason", "usage", "ttft_s", "seconds", "error"}
Chat = Callable[..., Awaitable[dict]]

FILE_TOOL = {"type": "function", "function": {
    "name": "get_file_size", "description": "Return the size of a file in bytes.",
    "parameters": {"type": "object", "properties": {"path": {"type": "string", "description": "Absolute file path"}},
                   "required": ["path"]}}}
WEATHER_TOOL = {"type": "function", "function": {
    "name": "get_weather", "description": "Current weather for a city.",
    "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}
TIME_TOOL = {"type": "function", "function": {
    "name": "get_time", "description": "Current local time for an IANA time zone such as Asia/Tokyo.",
    "parameters": {"type": "object", "properties": {"timezone": {"type": "string"}}, "required": ["timezone"]}}}
CITY_SCHEMA = {"type": "object", "properties": {"city": {"type": "string"}, "country": {"type": "string"},
                                                "population_millions": {"type": "number"}, "is_capital": {"type": "boolean"}},
               "required": ["city", "country", "population_millions", "is_capital"], "additionalProperties": False}


def _short(text: Any, n: int = 160) -> str:
    return " ".join(str(text or "").split())[:n]


def _res(ok: bool, reply: dict | None, detail: str, **extra) -> dict:
    out = {"ok": bool(ok), "detail": detail[:300]}
    if reply is not None:
        out.update({"seconds": round(float(reply.get("seconds") or 0), 3), "ttft_s": reply.get("ttft_s"),
                    "finish_reason": reply.get("finish_reason")})
        if reply.get("error"):
            out["error"] = _short(reply["error"], 240)
    out.update(extra)
    return out


def _assistant_turn(reply: dict) -> dict:
    msg: dict = {"role": "assistant", "content": reply.get("content") or ""}
    if reply.get("tool_calls"):
        msg["tool_calls"] = [{"id": c.get("id") or f"call_{i}", "type": "function",
                              "function": {"name": c.get("name"), "arguments": c.get("arguments") or "{}"}}
                             for i, c in enumerate(reply["tool_calls"])]
    return msg


async def _basic(chat: Chat) -> dict:
    r = await chat([{"role": "user", "content": "Reply with exactly one word: PONG"}], max_tokens=1024)
    ok = not r.get("error") and "pong" in (r.get("content") or "").lower()
    return _res(ok, r, "answered PONG" if ok else f"reply: {_short(r.get('content'))!r}",
                usage=bool(r.get("usage")), tokens_out=(r.get("usage") or {}).get("completion_tokens"))


async def _tool_single(chat: Chat) -> dict:
    msgs = [{"role": "user", "content": "How many bytes is the file /data/report.txt? Use the get_file_size tool to find out."}]
    r = await chat(msgs, tools=[FILE_TOOL], max_tokens=2048)
    if r.get("error"):
        return _res(False, r, "request failed")
    calls = r.get("tool_calls") or []
    if not calls:
        return _res(False, r, f"no tool call; reply: {_short(r.get('content'))!r}", called=False)
    args, why = check_call(tool_index([FILE_TOOL]), calls[0].get("name"), calls[0].get("arguments"))
    if why:
        return _res(False, r, why, called=True, args_valid=False)
    path_ok = "report.txt" in str(args.get("path"))
    msgs2 = msgs + [_assistant_turn(r), {"role": "tool", "tool_call_id": calls[0].get("id") or "call_0", "content": "4242"}]
    r2 = await chat(msgs2, tools=[FILE_TOOL], max_tokens=2048)
    used = "4242" in (r2.get("content") or "").replace(",", "").replace(" ", "")
    ok = path_ok and used and not r2.get("error")
    return _res(ok, r, "call + result used" if ok else f"path_ok={path_ok} result_used={used}; final: {_short(r2.get('content'))!r}",
                called=True, args_valid=True, result_used=used, final_seconds=round(float(r2.get("seconds") or 0), 3))


async def _tool_parallel(chat: Chat) -> dict:
    msgs = [{"role": "user", "content": "I need two independent facts at once: the current weather in Paris and the current "
                                        "time in Tokyo. Call both tools now, together in a single reply."}]
    r = await chat(msgs, tools=[WEATHER_TOOL, TIME_TOOL], max_tokens=2048, parallel_tool_calls=True)
    if r.get("error"):
        return _res(False, r, "request failed")
    idx = tool_index([WEATHER_TOOL, TIME_TOOL])
    calls = r.get("tool_calls") or []
    names, invalid = [], []
    for c in calls:
        _, why = check_call(idx, c.get("name"), c.get("arguments"))
        (invalid if why else names).append(why or c.get("name"))
    ok = {"get_weather", "get_time"} <= set(names) and not invalid
    return _res(ok, r, f"{len(calls)} call(s): {sorted(set(names))}" + (f"; invalid: {invalid[0]}" if invalid else ""),
                calls=len(calls))


async def _structured(chat: Chat) -> dict:
    rf = {"type": "json_schema", "json_schema": {"name": "city_facts", "strict": True, "schema": CITY_SCHEMA}}
    r = await chat([{"role": "user", "content": "Give the facts about Paris (city, country, population in millions, whether it is "
                                                "the capital) as a JSON object."}], response_format=rf, max_tokens=2048)
    if r.get("error"):
        return _res(False, r, "request failed (response_format may be unsupported)")
    text = (r.get("content") or "").strip()
    try:
        obj = json.loads(text)
        direct = True
    except ValueError:
        direct = False
        m = re.search(r"\{.*\}", _strip_noise(text), re.S)
        try:
            obj = json.loads(m.group(0)) if m else None
        except ValueError:
            obj = None
    why = validate(CITY_SCHEMA, obj) if obj is not None else "not JSON"
    ok = direct and not why
    return _res(ok, r, "valid JSON matching the schema" if ok else (why or "JSON only after removing surrounding text"),
                direct_json=direct, schema_valid=not why)


async def _reasoning(chat: Chat) -> dict:
    q = [{"role": "user", "content": "A train leaves at 14:35 and arrives at 17:10. How long is the trip in minutes? "
                                     "Answer with the number only."}]
    r = await chat(q, max_tokens=4096)
    if r.get("error"):
        return _res(False, r, "request failed")
    content = r.get("content") or ""
    present = bool((r.get("reasoning") or "").strip()) or "<think>" in content
    channel = "reasoning_content" if (r.get("reasoning") or "").strip() else ("inline_think" if "<think>" in content else "none")
    correct = "155" in _strip_noise(content)
    off = await chat(q, max_tokens=1024, thinking=False)
    off_present = bool((off.get("reasoning") or "").strip()) or "<think>" in (off.get("content") or "")
    return _res(present, r, f"channel={channel} correct={correct} thinking_off_suppresses={not off_present}",
                channel=channel, correct=correct, switch_off_works=(present and not off_present and not off.get("error")),
                reasoning_chars=len(r.get("reasoning") or ""))


async def _multi_turn(chat: Chat) -> dict:
    m1 = [{"role": "user", "content": "Remember this code word: TANGERINE-42. Reply only with OK."}]
    r1 = await chat(m1, max_tokens=1024)
    if r1.get("error"):
        return _res(False, r1, "request failed")
    m2 = m1 + [{"role": "assistant", "content": r1.get("content") or "OK"},
               {"role": "user", "content": "What was the code word? Reply with the code word only."}]
    r2 = await chat(m2, max_tokens=1024)
    ok = "TANGERINE-42" in (r2.get("content") or "").upper().replace(" ", "")
    return _res(ok, r2, "kept the code word" if ok else f"reply: {_short(r2.get('content'))!r}")


async def _json_action(chat: Chat) -> dict:
    """The fallback protocol itself: a tool call as JSON, then a final answer that uses the tool result."""
    sys_ = {"role": "system", "content": json_protocol_prompt([FILE_TOOL])}
    u = {"role": "user", "content": "How many bytes is the file /data/report.txt?"}
    r = await chat([sys_, u], max_tokens=2048)
    if r.get("error"):
        return _res(False, r, "request failed")
    idx = tool_index([FILE_TOOL])
    act, why = parse_json_action(r.get("content") or "")
    calls = None
    if act:
        calls, _, why = check_action(act, idx)
    repaired = False
    if not calls:
        msgs = [sys_, u, {"role": "assistant", "content": r.get("content") or ""},
                {"role": "user", "content": repair_message(why or "no tool call; use the get_file_size tool")}]
        r = await chat(msgs, max_tokens=2048)
        act, why = parse_json_action(r.get("content") or "")
        calls = check_action(act, idx)[0] if act else None
        repaired = True
    if not calls:
        return _res(False, r, f"no valid JSON tool action ({why}); reply: {_short(r.get('content'))!r}", repaired=repaired)
    m2 = [sys_, u, {"role": "assistant", "content": json.dumps({"tool": calls[0][0], "args": calls[0][1]})},
          {"role": "user", "content": "Tool result for get_file_size:\n4242"}]
    r2 = await chat(m2, max_tokens=2048)
    act2, why2 = parse_json_action(r2.get("content") or "")
    final = check_action(act2, idx)[1] if act2 else None
    ok = final is not None and "4242" in str(final).replace(",", "")
    return _res(ok, r, "tool action + final answer" if ok else f"final missing or wrong ({why2 or 'no 4242'})", repaired=repaired)


def _overlapped(each: list[float]) -> bool | None:
    """Served side by side (two free slots) rather than one after the other. Each request's time includes its wait inside the
    server, so one slot shows as one request taking about twice as long as the other; two slots as two similar times."""
    if len(each) != 2 or min(each) <= 0:
        return None
    return max(each) / min(each) < 1.5


async def _concurrent(chat: Chat) -> dict:
    t0 = time.monotonic()
    a, b = await asyncio.gather(_basic(chat), _basic(chat))
    wall = time.monotonic() - t0
    each = [float(a.get("seconds") or 0), float(b.get("seconds") or 0)]
    overlapped = _overlapped(each)
    ok = a["ok"] and b["ok"]
    return {"ok": ok, "detail": f"both answered={ok} wall={wall:.2f}s each={each[0]:.2f}s/{each[1]:.2f}s overlapped={overlapped}",
            "wall_s": round(wall, 3), "sum_s": round(sum(each), 3), "seconds_each": [round(x, 3) for x in each],
            "overlapped": overlapped}


TESTS: list[tuple[str, Callable[[Chat], Awaitable[dict]]]] = [
    ("stream_basic", _basic), ("tool_single", _tool_single), ("tool_parallel", _tool_parallel), ("structured", _structured),
    ("reasoning", _reasoning), ("multi_turn", _multi_turn), ("json_action", _json_action), ("concurrent", _concurrent),
]


async def run_battery(chat: Chat, *, include: set[str] | None = None, per_test_timeout: float = 420.0) -> dict:
    """Run every probe (or `include`), each bounded by a timeout; one failing test never stops the others."""
    out: dict[str, dict] = {}
    for name, fn in TESTS:
        if include is not None and name not in include:
            continue
        t0 = time.monotonic()
        try:
            out[name] = await asyncio.wait_for(fn(chat), timeout=per_test_timeout)
        except asyncio.TimeoutError:
            out[name] = {"ok": False, "detail": f"timed out after {per_test_timeout:.0f} s", "error": "timeout"}
        except Exception as e:  # noqa: BLE001  (a probe failure is a result, not a crash)
            out[name] = {"ok": False, "detail": f"probe raised {type(e).__name__}", "error": _short(e, 200)}
        out[name].setdefault("seconds", round(time.monotonic() - t0, 3))
        if name == "stream_basic" and not out[name]["ok"] and out[name].get("error"):
            break  # the model does not answer at all: the rest would only repeat the infrastructure error
    return {"battery": BATTERY_VERSION, "tests": out, "summary": summarize(out)}


def _concurrent_overlapped(t: dict) -> bool | None:
    if t.get("seconds_each"):
        return _overlapped(t["seconds_each"])
    if t.get("wall_s") and t.get("sum_s"):  # battery 1 kept only wall and sum: the slower one took ~wall, the other the rest
        slow = float(t["wall_s"])
        return _overlapped([slow, float(t["sum_s"]) - slow])
    return None


def summarize(tests: dict[str, dict]) -> dict:
    """Capabilities claimed from a battery run. An infrastructure failure (the basic request errored) claims nothing."""
    g = lambda k: tests.get(k) or {}  # noqa: E731
    basic = g("stream_basic")
    if not basic.get("ok"):
        return {"verdict": "error" if basic.get("error") else "failed", "tools": None,
                "detail": basic.get("detail") or "the model did not answer the basic request"}
    tools = "native" if g("tool_single").get("ok") else ("json" if g("json_action").get("ok") else "none")
    multi = g("multi_turn").get("ok") if "multi_turn" in tests else None
    verdict = ("native" if tools == "native" and multi is not False else
               "json_fallback" if tools == "json" and multi is not False else "chat_only")
    return {
        "verdict": verdict,
        "tools": tools,
        "parallel_tool_calls": bool(g("tool_parallel").get("ok")) if "tool_parallel" in tests else None,
        "structured": bool(g("structured").get("ok")) if "structured" in tests else None,
        "reasoning": bool(g("reasoning").get("ok")) if "reasoning" in tests else None,
        "reasoning_channel": g("reasoning").get("channel"),
        "reasoning_switch_off": g("reasoning").get("switch_off_works"),
        "multi_turn": multi,
        "json_action": bool(g("json_action").get("ok")) if "json_action" in tests else None,
        "concurrent_ok": g("concurrent").get("ok") if "concurrent" in tests else None,
        "concurrent_overlapped": _concurrent_overlapped(g("concurrent")),
        "latency_s": basic.get("seconds"),
        "ttft_s": basic.get("ttft_s"),
    }
