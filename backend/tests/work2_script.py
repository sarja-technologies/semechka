"""A deterministic "model" for the Work integration tests and tests/work2_devserver.py: SCRIPTED replies that the fake llama.cpp
router (tests/fake_work2_router.py, SCRIPT["fn"]) streams back to the REAL engine, model client and tools. Every reply is
decided from the request alone, the way a model would decide it: which agent asks (a [[tag]] in its task, the first user
message), which tools it already called (its assistant turns) and what they answered (the tool messages). Nothing here touches
the engine or the database.

The research run (`research_lead` + `research_sub`) is the realistic one: the lead spawns two (or three) research subagents
that run at the same time; each searches the web, reads a page and records a verified finding; the lead lists the sources,
compiles a cited report, publishes it as an artifact, checks it with a terminal command (an approval in Ask mode) and answers
with [n] citations.
"""
from __future__ import annotations

import json
import re
import threading
import time

SITES = {
    "alpha": ("https://alpha-research.org/heat-pumps/market-2026", "Alpha Research: European heat pump market 2026",
              "Alpha Research estimates the European heat pump market at 14.2 billion euros in 2026, up 9 percent on 2025. "
              "Installations grew fastest in Poland and Italy. Subsidy cuts in Germany slowed residential sales in the spring."),
    "beta": ("https://beta-insights.net/reports/heat-pump-competitors", "Beta Insights: heat pump competitor survey",
             "Beta Insights finds the five largest heat pump makers hold 58 percent of the European market. Daikin and "
             "Viessmann lead; new entrants from Asia doubled their share since 2023 on price."),
    "gamma": ("https://gamma-policy.eu/briefs/heat-pump-subsidies", "Gamma Policy: subsidy outlook for heat pumps",
              "Gamma Policy expects subsidy budgets for heat pumps to fall by a fifth in 2027 in three large member states, "
              "while the EU levy on fossil heating raises the operating-cost advantage of heat pumps."),
}
TOPIC = {"alpha": "market size", "beta": "competitors", "gamma": "subsidies"}
REPORT_TITLE = "European heat pumps 2026"
CHECK_COMMAND = "echo report-checked && wc -w report.md"


def install_pages(fake) -> None:
    """Give the fake workhost the pages and search results the research script reads."""
    for key, (url, title, text) in SITES.items():
        fake.add_page(url, title, text, published="2026-10-01")
        fake.add_search(key, [url])
        fake.add_search(TOPIC[key], [url])


# ---- reply builders (fake router plans) -------------------------------------------------------------------------------------
def say(text: str, delay: float = 0.0) -> dict:
    return {"content": text, "delay": delay}


def call(name: str, delay: float = 0.0, **args) -> dict:
    return {"tool_calls": [(name, args)], "delay": delay}


def calls(*pairs, delay: float = 0.0) -> dict:
    return {"tool_calls": list(pairs), "delay": delay}


def _text(m: dict) -> str:
    c = m.get("content")
    if isinstance(c, list):
        return " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    return str(c or "")


def first_user(messages: list[dict]) -> str:
    return next((_text(m) for m in messages if m.get("role") == "user"), "")


def tag_of(messages: list[dict]) -> str:
    c = first_user(messages)
    i = c.find("[[")
    return c[i + 2:c.index("]]", i)] if i >= 0 and "]]" in c[i:] else ""


def tool_results(messages: list[dict]) -> list[str]:
    return [_text(m) for m in messages if m.get("role") == "tool"]


def turn_of(messages: list[dict]) -> int:
    return sum(1 for m in messages if m.get("role") == "assistant")


def history(messages: list[dict]) -> list[tuple[str, dict, str]]:
    """[(tool name, arguments, result text)] of every tool call made so far, in order."""
    out, by_id = [], {}
    for m in messages:
        if m.get("role") == "assistant":
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except ValueError:
                    args = {}
                by_id[tc.get("id")] = len(out)
                out.append([fn.get("name") or "", args, ""])
        elif m.get("role") == "tool" and m.get("tool_call_id") in by_id:
            out[by_id[m["tool_call_id"]]][2] = _text(m)
    return [tuple(x) for x in out]


def results_of(messages: list[dict], tool: str) -> list[str]:
    return [r for (n, _a, r) in history(messages) if n == tool]


# ---- the registry ------------------------------------------------------------------------------------------------------------
class Script:
    """tag -> fn(turn, messages, tools) -> plan. The default tag ('') is the research lead, 'sub:<site>' a researcher. Every
    agent turn is logged (tag, turn, wall-clock time, tools offered, the system prompt) so tests can see which agents ran at
    the same time and what context each one was given."""

    def __init__(self, delay: float = 0.0):
        self.fns: dict[str, object] = {"": research_lead, "research": research_lead, "research3": research_lead}
        self.log: list[dict] = []
        self.lock = threading.Lock()
        self.delay = delay                   # extra seconds before every agent reply (a slow model)
        self.memory_reply = json.dumps({"memories": [{"text": "Prefers sources from 2026 or later.", "kind": "preference",
                                                      "scope": "profile"}], "decisions": []})

    def on(self, tag: str, fn) -> None:
        self.fns[tag] = fn

    def calls_for(self, tag: str) -> list[dict]:
        with self.lock:
            return [x for x in self.log if x["tag"] == tag]

    def systems(self) -> list[str]:
        with self.lock:
            return [x["system"] for x in self.log]

    def __call__(self, body: dict) -> dict | None:
        msgs = body.get("messages") or []
        system = _text(msgs[0]) if msgs and msgs[0].get("role") == "system" else ""
        if system.startswith("You extract durable notes"):         # the memory proposer (work/memory.py)
            return {"content": self.memory_reply}
        if not body.get("tools"):
            return None                                            # not an agent turn: the router's built-in behaviour
        tag = tag_of(msgs)
        fn = self.fns.get(tag) or (research_sub if tag.startswith("sub:") else None)
        turn = turn_of(msgs)
        entry = {"tag": tag, "turn": turn, "t": time.time(), "model": body.get("model"), "system": system,
                 "user": first_user(msgs), "tools": [t["function"]["name"] for t in body.get("tools") or []]}
        with self.lock:
            self.log.append(entry)
        plan = fn(turn, msgs, entry["tools"]) if fn is not None else {"content": f"(no script for {tag!r})"}
        if self.delay:
            plan = {**plan, "delay": plan.get("delay", 0.0) + self.delay}
        return plan


# ---- the research run ---------------------------------------------------------------------------------------------------------
URL = re.compile(r"https?://[^\s\"'<>)\]]+")
CITE = re.compile(r"Recorded as source \[(\d+)\]")


def research_sub(turn: int, msgs: list[dict], tools: list[str]) -> dict:
    """[[sub:<site>]]: search, read the page, record a verified finding, answer with the citation."""
    key = tag_of(msgs).split(":", 1)[1].split()[0]
    url, title, text = SITES[key]
    done = {n for (n, _a, _r) in history(msgs)}
    if "web_search" not in done:
        return call("web_search", delay=0.6, q=f"European heat pump {TOPIC[key]} {key} 2026")
    if "fetch_url" not in done:
        found = [u for r in results_of(msgs, "web_search") for u in URL.findall(r) if key in u] or [url]
        return call("fetch_url", url=found[0])
    page = (results_of(msgs, "fetch_url") or [""])[-1]
    m = CITE.search(page)
    n = int(m.group(1)) if m else None
    claim = text.split(". ")[0] + "."
    if "record_finding" not in done:
        return call("record_finding", claim=claim, status="verified" if n else "assumption", confidence=0.8,
                    sources=[n] if n else [])
    return say(f"{title}: {claim[:-1]} [{n}]." if n else f"{title}: the page could not be read.", delay=0.3)


def lead_keys(msgs: list[dict]) -> list[str]:
    first = first_user(msgs)
    return ["alpha", "beta", "gamma"] if "research3" in first or "three" in first.lower() else ["alpha", "beta"]


def source_numbers(msgs: list[dict], keys: list[str]) -> dict[str, int]:
    """site -> its [n] in this run, read from list_sources' answer ('[1] <title> - <site> ...')."""
    nums: dict[str, int] = {}
    for r in results_of(msgs, "list_sources"):
        for k in keys:
            m = re.search(r"\[(\d+)\] " + re.escape(SITES[k][1]), r)
            if m:
                nums[k] = int(m.group(1))
    return nums


def research_lead(turn: int, msgs: list[dict], tools: list[str]) -> dict:
    """The lead (default tag, or [[research]] / [[research3]]): spawn, wait, list, compile, publish, check, answer."""
    keys = lead_keys(msgs)
    h = history(msgs)
    done = [n for (n, _a, _r) in h]
    if "spawn_agent" not in done:
        return calls(*[("spawn_agent", {"title": f"Research: {TOPIC[k]}", "role": "research",
                                        "brief": f"[[sub:{k}]] Find the European heat pump {TOPIC[k]} for 2026 and record "
                                                 "one verified finding with its source."}) for k in keys])
    if "wait_for" not in done:
        return call("wait_for")
    if "list_sources" not in done:
        return call("list_sources")
    nums = source_numbers(msgs, keys)
    if "compile_report" not in done:
        secs = [{"heading": TOPIC[k].capitalize(), "markdown": SITES[k][2].split(". ")[0] + f" [{nums[k]}]."}
                for k in keys if k in nums]
        return call("compile_report", title=REPORT_TITLE, sections=secs or [{"markdown": "No sources could be read."}])
    if "publish_artifact" not in done:
        m = re.search(r"Report id: ([0-9a-f]+)", results_of(msgs, "compile_report")[-1])
        return call("publish_artifact", title=REPORT_TITLE, kind="report", report_id=m.group(1) if m else "")
    if "run_command" in tools and "run_command" not in done:
        return call("run_command", command=CHECK_COMMAND)
    cites = " ".join(f"{TOPIC[k].capitalize()}: see [{nums[k]}]." for k in keys if k in nums)
    return say(f"The European heat pump market is about 14.2 billion euros in 2026 [{nums.get('alpha', 1)}]. {cites} "
               f"The full report \"{REPORT_TITLE}\" is published as an artifact.")


def research_lead_planned(turn: int, msgs: list[dict], tools: list[str]) -> dict:
    """The dev server's lead (any message without a [[tag]]): a written plan of three research tasks (the supervisor starts
    them as subagents, at the same time), then the same steps as research_lead. "two" in the message makes it two tasks."""
    keys = ["alpha", "beta"] if " two " in f" {first_user(msgs).lower()} " else ["alpha", "beta", "gamma"]
    done = [n for (n, _a, _r) in history(msgs)]
    if "plan_revise" in tools and "plan_revise" not in done and "spawn_agent" not in done:
        return call("plan_revise", notes="One researcher per question; the lead compiles and checks the report.",
                    tasks=[{"key": k, "title": f"Research: {TOPIC[k]}", "role": "research",
                            "brief": f"[[sub:{k}]] Find the European heat pump {TOPIC[k]} for 2026 and record one verified "
                                     "finding with its source."} for k in keys])
    if "wait_for" not in done:
        return call("wait_for")
    if "list_sources" not in done:
        return call("list_sources")
    nums = source_numbers(msgs, keys)
    if "compile_report" not in done:
        secs = [{"heading": TOPIC[k].capitalize(), "markdown": SITES[k][2].split(". ")[0] + f" [{nums[k]}]."}
                for k in keys if k in nums]
        return call("compile_report", title=REPORT_TITLE, sections=secs or [{"markdown": "No sources could be read."}])
    if "publish_artifact" not in done:
        m = re.search(r"Report id: ([0-9a-f]+)", results_of(msgs, "compile_report")[-1])
        return call("publish_artifact", title=REPORT_TITLE, kind="report", report_id=m.group(1) if m else "")
    if "run_command" in tools and "run_command" not in done:
        return call("run_command", command=CHECK_COMMAND)
    cites = " ".join(f"{TOPIC[k].capitalize()}: see [{nums[k]}]." for k in keys if k in nums)
    return say(f"## European heat pumps 2026\n\nThe market is about 14.2 billion euros in 2026 [{nums.get('alpha', 1)}]. "
               f"{cites}\n\nThe full report \"{REPORT_TITLE}\" is published as an artifact.")
