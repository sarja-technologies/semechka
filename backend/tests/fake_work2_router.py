"""A FAKE of the Spark's llama.cpp router for the Work model tests (tests/test_work2_models.py). It is a test double of an
external service, not a model: answers are scripted from the prompt so the capability battery, the native tool-call stream, the
JSON fallback, response_format, errors and cancellation can be exercised without any real model.

Shapes follow what was measured on the real router (b1-8d60873): /v1/models status.value loaded|unloaded|loading and `meta.n_ctx`
once loaded; /props build_info + max_instances; /models/load answers at once and the model is loaded a moment later;
/models/unload; streamed chat with reasoning_content, content and tool_calls deltas (arguments in pieces); usage in the last chunk.

Per-model behaviour (FLAGS[id]): tools (emits native tool calls), parallel (both calls in one reply), structured (honours
response_format), reasoning (streams reasoning_content unless enable_thinking is false), json_ok (follows the JSON-action
protocol), sloppy (first protocol reply is prose: needs the repair turn), bad_args (tool call with wrong argument types),
retention (remembers earlier turns).

Scripted mode (the Work integration tests and tests/work2_devserver.py): SCRIPT["fn"] = fn(body) -> plan | None decides the reply
of every chat call from the request (None falls back to the built-in behaviour). A plan is {"tool_calls": [(name, args), ...]}
or {"content": str}, optionally with "delay" (seconds before the first chunk). CFG["models_delay"] adds latency to /v1/models
and /props (to prove no write transaction waits on the router)."""
import asyncio
import json
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

KEY = "test-work2-router-key"
BUILD = "b-test-1"
app = FastAPI()
CALLS: list[tuple[str, dict]] = []
STATE: dict[str, dict] = {}
CFG: dict = {}
DEFAULT_FLAGS = {"tools": True, "parallel": True, "structured": True, "reasoning": False, "json_ok": True, "sloppy": False,
                 "bad_args": False, "retention": True}
FLAGS: dict[str, dict] = {}
SCRIPT: dict = {"fn": None}
# Router ids shaped like the Spark's (so the role defaults and family labels apply); the weights behind them are fictional.
MODELS = ("qwen3.6-35b-a3b", "qwen3.6-35b-a3b--long", "qwen3-4b-instruct-2507", "gemma-4-26b-a4b", "qwen3-coder-next",
          "gpt-oss-120b", "tiny-1b", "olmo-json-7b", "qwen3.8-27b", "qwen3.8-27b--long", "notools-12b", "qwen3-embedding-0.6b")


def reset(loaded=(), flags: dict | None = None, n_ctx: dict | None = None):
    CALLS.clear()
    STATE.clear()
    FLAGS.clear()
    CFG.update(load_delay=0.2, disconnected=0, streams_open=0, max_instances=3, build=BUILD, models_delay=0.0)
    SCRIPT["fn"] = None
    for m in MODELS:
        STATE[m] = {"state": "loaded" if m in loaded else "unloaded", "ready_at": 0.0, "n_ctx": (n_ctx or {}).get(m, 32768)}
        FLAGS[m] = dict(DEFAULT_FLAGS)
    FLAGS["qwen3.6-35b-a3b"].update(reasoning=True)
    FLAGS["qwen3-4b-instruct-2507"].update(parallel=False)
    FLAGS["gemma-4-26b-a4b"].update(reasoning=True)
    FLAGS["olmo-json-7b"].update(tools=False, json_ok=True, sloppy=True, structured=False)
    FLAGS["notools-12b"].update(tools=False, json_ok=False, structured=False, retention=False)
    for k, v in (flags or {}).items():
        FLAGS[k].update(v)


reset()


def _auth(req: Request):
    if req.headers.get("authorization") != f"Bearer {KEY}":
        return JSONResponse({"error": {"code": 401, "message": "Invalid API Key"}}, status_code=401)


def _state(m):
    s = STATE[m]
    if s["state"] == "loading" and time.monotonic() >= s["ready_at"]:
        s["state"] = "loaded"
    return s["state"]


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/props")
def props(req: Request):
    if (e := _auth(req)):
        return e
    if CFG.get("models_delay"):
        time.sleep(CFG["models_delay"])
    return {"role": "router", "build_info": CFG["build"], "max_instances": CFG["max_instances"], "models_autoload": True}


@app.get("/v1/models")
def models(req: Request):
    if (e := _auth(req)):
        return e
    CALLS.append(("models", {}))
    if CFG.get("models_delay"):
        time.sleep(CFG["models_delay"])
    out = []
    for m in MODELS:
        st = _state(m)
        row = {"id": m, "object": "model", "status": {"value": st, "args": ["/secret/llama-server"]},
               "architecture": {"input_modalities": ["text", "image"] if (m == "gemma-4-26b-a4b" or m.startswith("qwen4-")) else ["text"]},
               "context_length": 262144}
        if st == "loaded":
            row["meta"] = {"n_ctx": STATE[m]["n_ctx"], "n_ctx_train": 262144}
        out.append(row)
    return {"object": "list", "data": out}


@app.post("/models/load")
async def load(req: Request):
    if (e := _auth(req)):
        return e
    body = await req.json()
    CALLS.append(("load", body))
    m = body.get("model")
    if m not in STATE:
        return JSONResponse({"error": {"code": 404, "message": "not found"}}, status_code=404)
    if _state(m) != "unloaded":
        return JSONResponse({"error": {"code": 400, "message": "model is already running"}}, status_code=400)
    STATE[m].update(state="loading", ready_at=time.monotonic() + CFG["load_delay"])
    return {"success": True}


@app.post("/models/unload")
async def unload(req: Request):
    if (e := _auth(req)):
        return e
    body = await req.json()
    CALLS.append(("unload", body))
    if body.get("model") in STATE:
        STATE[body["model"]]["state"] = "unloaded"
    return {"success": True}


def _text_of(msg) -> str:
    c = msg.get("content")
    if isinstance(c, list):
        return " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    return str(c or "")


def _plan(body: dict) -> dict:
    """What to answer: {"tool_calls": [...]} | {"content": str} | {"error": (status, message)} | {"slow": n}."""
    if SCRIPT["fn"] is not None:
        plan = SCRIPT["fn"](body)
        if plan is not None:
            return plan
    m = body["model"]
    f = FLAGS[m]
    msgs = body["messages"]
    last = _text_of(msgs[-1])
    every = " ".join(_text_of(x) for x in msgs)
    system = _text_of(msgs[0]) if msgs and msgs[0].get("role") == "system" else ""
    if "toolong" in last:
        return {"error": (400, "request (99000 tokens) exceeds the available context size (32768 tokens), try increasing it")}
    if "busy503" in last:
        return {"error": (503, "Loading model")}
    if "busy429" in last:
        return {"error": (429, "too many requests: all slots are busy")}
    if "slowstream" in last:
        return {"slow": 400}
    tools = body.get("tools") or []
    names = {t["function"]["name"] for t in tools}
    if tools and f["tools"]:
        if msgs[-1].get("role") == "tool":
            return {"content": f"The answer is {_text_of(msgs[-1])}."}
        if {"get_weather", "get_time"} <= names:
            calls = [("get_weather", {"city": "Paris"}), ("get_time", {"timezone": "Asia/Tokyo"})]
            return {"tool_calls": calls if f["parallel"] else calls[:1]}
        if "get_file_size" in names:
            return {"tool_calls": [("get_file_size", {"path": 42} if f["bad_args"] else {"path": "/data/report.txt"})]}
        if "write_file" in names:
            return {"tool_calls": [("write_file", {"path": "a.txt"} if f["bad_args"] else {"path": "a.txt", "text": "hi"})]}
    if "Reply with exactly ONE JSON object" in system:
        if not f["json_ok"]:
            return {"content": "Sure, I would check the file size for you."}
        if msgs[-1].get("role") == "user" and _text_of(msgs[-1]).startswith("Tool result"):
            return {"content": json.dumps({"final": "The file has 4242 bytes."})}
        if f["sloppy"] and not any("could not be used" in _text_of(x) for x in msgs):
            return {"content": "I will use the get_file_size tool now."}
        if "unknown-tool-please" in every:
            return {"content": json.dumps({"tool": "delete_everything", "args": {}})}
        return {"content": "```json\n" + json.dumps({"tool": "get_file_size", "args": {"path": "/data/report.txt"}}) + "\n```"}
    rf = body.get("response_format")
    if rf:
        if not f["structured"]:
            return {"content": "Paris is the capital of France."}
        if "alwayswrong" in every or ("wrongshape" in last and not any("could not be used" in _text_of(x) for x in msgs)):
            return {"content": json.dumps({"city": "Paris"})}
        return {"content": json.dumps({"city": "Paris", "country": "France", "population_millions": 2.1, "is_capital": True})}
    if "JSON schema" in system and "Paris" in last:  # prompt-emulated response_format
        return {"content": json.dumps({"city": "Paris", "country": "France", "population_millions": 2.1, "is_capital": True})}
    if "PONG" in last:
        return {"content": "PONG"}
    if "code word" in last.lower() and "What was" in last:
        return {"content": "TANGERINE-42" if f["retention"] else "I do not remember."}
    if "code word" in last.lower():
        return {"content": "OK"}
    if "14:35" in last:
        return {"content": "155"}
    return {"content": "Hello from the fake router."}


@app.post("/v1/chat/completions")
async def chat(req: Request):
    if (e := _auth(req)):
        return e
    body = await req.json()
    CALLS.append(("chat", body))
    m = body.get("model")
    if m not in STATE:
        return JSONResponse({"error": {"code": 404, "message": "model not found"}}, status_code=404)
    if _state(m) != "loaded":  # the real router would load it on demand; the adapter always loads first
        return JSONResponse({"error": {"code": 503, "message": "model not loaded"}}, status_code=503)
    scripted = SCRIPT["fn"] is not None
    plan = _plan(body)
    if "error" in plan:
        code, msg = plan["error"]
        return JSONResponse({"error": {"code": code, "message": msg}}, status_code=code)
    f = FLAGS[m]
    think = f["reasoning"] and (body.get("chat_template_kwargs") or {}).get("enable_thinking") is not False

    def ev(delta, fin=None):
        return "data: " + json.dumps({"choices": [{"index": 0, "delta": delta, "finish_reason": fin}]}) + "\n\n"

    def pieces(text: str) -> list[str]:                        # words, or single characters when the plan says so
        if plan.get("chars"):
            return list(text)
        words = text.split(" ")
        return [w + " " for w in words[:-1]] + words[-1:]

    async def gen():
        CFG["streams_open"] += 1
        try:
            if plan.get("delay"):
                await asyncio.sleep(plan["delay"])
            wd = float(plan.get("word_delay") or 0.0)     # seconds between streamed words (a visibly streaming model)
            if think:
                for part in pieces(plan["reasoning"]) if plan.get("reasoning") else ["Let me ", "work it out."]:
                    yield ev({"reasoning_content": part})
                    if wd:
                        await asyncio.sleep(wd)
            if "slow" in plan:
                for i in range(plan["slow"]):
                    yield ev({"content": f"w{i} "})
                    await asyncio.sleep(0.05)
                yield ev({}, "stop")
            elif "tool_calls" in plan:
                if plan.get("content"):                            # a sentence before the calls, as real models often do
                    for w in plan["content"].split(" "):
                        yield ev({"content": w + " "})
                        if wd:
                            await asyncio.sleep(wd)
                tag = uuid.uuid4().hex[:8] if scripted else ""     # a real router's ids differ on every turn
                for i, (name, args) in enumerate(plan["tool_calls"]):
                    raw = json.dumps(args)
                    yield ev({"tool_calls": [{"index": i, "id": f"call_{tag}{i}", "type": "function",
                                              "function": {"name": name, "arguments": ""}}]})
                    size = max(1, -(-len(raw) // int(plan.get("arg_pieces") or 2)))     # many pieces: a call that is visibly written
                    for at in range(0, len(raw), size):
                        yield ev({"tool_calls": [{"index": i, "function": {"arguments": raw[at:at + size]}}]})
                        if wd and plan.get("arg_pieces"):
                            await asyncio.sleep(wd)
                yield ev({}, "tool_calls")
            else:
                for w in pieces(plan["content"]):
                    yield ev({"content": w})
                    if wd:
                        await asyncio.sleep(wd)
                yield ev({}, "stop")
            yield "data: " + json.dumps({"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 7},
                                         "timings": {"prompt_per_second": 900.0, "predicted_per_second": 70.0}}) + "\n\n"
            yield "data: [DONE]\n\n"
        except (asyncio.CancelledError, GeneratorExit):
            CFG["disconnected"] += 1
            raise
        finally:
            CFG["streams_open"] -= 1
    return StreamingResponse(gen(), media_type="text/event-stream")
