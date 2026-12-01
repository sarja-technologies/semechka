"""The scripted run of the REAL-backend dev server for the web end-to-end tests (tests/work2_devserver.py --script web; test
code, not packaged). Like tests/work2_script.py it decides every agent turn from the request alone (the [[tag]] in the agent's
task, the permission mode named in its system prompt, the tools it already called and what they answered), and nothing here
touches the engine or the database: the real engine, model client, policy and tools run it.

What a person sees when they send any message (no [[tag]]):
  1. The lead says what it will do and writes a plan of three research tasks (three researchers start at the same time).
  2. Market size: search, read a page, record a VERIFIED finding.
     Competitors: search, read two pages that disagree, record a CONFLICTING finding, save notes/competitors.md (a file
     write: an approval in Ask mode).
     Subsidies: in Ask mode it reads the page (fetch_url); otherwise it uses its browser (open, click, screenshot, read),
     then records an ASSUMPTION.
  3. The lead waits, lists the sources and records an OPEN question. In Automatic / Full mode it writes data/market.csv,
     README.md and chart.html into the workspace.
  4. The lead runs `python3 chart.py` (an approval in Ask mode). Denied: it says so and leaves the chart out.
  5. It publishes the chart (an HTML artifact, sandboxed in the panel), compiles the cited report, publishes it, and answers
     with a table and [n] citations.
Every reply streams word by word (`word_delay`), and the lead's model streams its reasoning, so the live view is visible.
A message that starts with [[watch]] starts two helpers that think and write files slowly enough to be watched (the sidebar's
running agents, live thoughts, a file as it is written). A message that starts with [[slow]] runs the same work with a second more per step (tests that steer, pause or reload a run
while it works).
"""
from __future__ import annotations

import re

from . import work2_script as base
from .work2_script import SITES, TOPIC, call, calls, first_user, history, results_of, tag_of

# a second page for the competitors task: it disagrees with Beta Insights on the market share of the five largest makers
SITES_EXTRA = {
    "delta": ("https://delta-heat.com/insights/market-share-2026", "Delta Heat: who sells Europe's heat pumps",
              "Delta Heat counts the five largest heat pump makers at 47 percent of European sales in 2026, well below other "
              "estimates, because it includes installer brands. Local makers in Poland and Italy grew fastest."),
}
CHART_HTML = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Market by segment</title>"
              "<style>body{font:15px/1.5 system-ui,sans-serif;margin:24px;color:#1f2328}h1{font-size:18px}"
              ".bar{height:22px;background:#3b6ea8;border-radius:3px;margin:4px 0 12px}td{padding:2px 12px 2px 0}</style>"
              "</head><body><h1>European heat pump market by segment, 2026</h1>"
              "<table><tr><td>Residential</td><td>9.1 bn EUR</td></tr><tr><td>Commercial</td><td>3.6 bn EUR</td></tr>"
              "<tr><td>Industrial</td><td>1.5 bn EUR</td></tr></table>"
              "<div class=\"bar\" style=\"width:64%\"></div><div class=\"bar\" style=\"width:25%\"></div>"
              "<div class=\"bar\" style=\"width:11%\"></div></body></html>")
MARKET_CSV = ("segment,value_eur_bn,share,source\nResidential,9.1,64%,[1]\nCommercial,3.6,25%,[1]\nIndustrial,1.5,11%,[1]\n")
README = ("# Heat pump market 2026\n\nWorking files of the market sizing.\n\n- `data/market.csv`: the market by segment\n"
          "- `chart.html`: the chart of the same numbers\n- `notes/competitors.md`: what the competitor sources say\n")
WORD_DELAY = 0.04          # seconds between streamed words; tests/work2_devserver.py scales it with --speed
SLOW_STEP = 1.0            # extra seconds per step of a [[slow]] run


def install_pages(fake) -> None:
    base.install_pages(fake)
    for key, (url, title, text) in SITES_EXTRA.items():
        fake.add_page(url, title, text, published="2026-09-12")
    fake.add_search("competitors", [SITES["beta"][0], SITES_EXTRA["delta"][0]])


def mode_of(msgs: list[dict]) -> str:
    system = base._text(msgs[0]) if msgs and msgs[0].get("role") == "system" else ""
    m = re.search(r"Permission mode: (Ask|Automatic|Full Workspace Access)", system)
    return {"Ask": "ask", "Automatic": "auto", "Full Workspace Access": "full"}.get(m.group(1) if m else "Ask", "ask")


def _say(text: str, delay: float = 0.0, **extra) -> dict:
    return {"content": text, "delay": delay, "word_delay": WORD_DELAY, **extra}


def _slow(plan: dict, slow: bool) -> dict:
    return {**plan, "delay": (plan.get("delay") or 0.0) + SLOW_STEP} if slow else plan


def _cite(text: str) -> int | None:
    m = base.CITE.search(text or "")
    return int(m.group(1)) if m else None


def _denied(result: str) -> bool:
    return result.startswith("The person denied this action")


# ---- researchers ------------------------------------------------------------------------------------------------------------
def web_sub(turn: int, msgs: list[dict], tools: list[str]) -> dict:
    """[[web:<key>]] (or [[web:<key>:slow]]): one research task of the web run."""
    tag = tag_of(msgs)
    return _slow(_web_sub(tag.split(":")[1], msgs, tools), tag.endswith(":slow"))


def _web_sub(key: str, msgs: list[dict], tools: list[str]) -> dict:
    url, title, text = SITES[key]
    h = history(msgs)
    done = [n for (n, _a, _r) in h]
    browse = key == "gamma" and mode_of(msgs) != "ask" and "browser_open" in tools
    if key == "gamma" and browse:
        if "browser_open" not in done:
            return call("browser_open", delay=0.4, url=url)
        if "browser_click" not in done:
            return call("browser_click", text="Subsidy table", description="the table of subsidy budgets")
        if "browser_screenshot" not in done:
            return call("browser_screenshot")
        if "browser_extract" not in done:
            return call("browser_extract")
        n = _cite((results_of(msgs, "browser_extract") or [""])[-1])
        if "record_finding" not in done:
            return call("record_finding", claim="Subsidy budgets for heat pumps are likely to fall by about a fifth in 2027.",
                        status="assumption", confidence=0.55, sources=[n] if n else [],
                        notes="One policy brief; the budgets are not adopted yet.")
        if "browser_close" not in done:
            return call("browser_close")
        return _say(f"Subsidy budgets will probably fall by about a fifth in 2027 [{n}], an assumption from one policy brief.")
    if "web_search" not in done:
        return call("web_search", delay=0.5, q=f"European heat pump {TOPIC[key]} {key} 2026")
    if key == "beta":
        fetched = results_of(msgs, "fetch_url")
        if len(fetched) == 0:
            return call("fetch_url", url=url)
        if len(fetched) == 1:
            return call("fetch_url", url=SITES_EXTRA["delta"][0])
        nums = [x for x in (_cite(r) for r in fetched) if x]
        if "record_finding" not in done:
            return call("record_finding", claim="The five largest makers hold between 47 and 58 percent of the European market.",
                        status="conflicting", confidence=0.6, sources=nums,
                        notes="Beta Insights counts manufacturers only; Delta Heat includes installer brands.")
        if "write_file" not in done:
            return {**_say("Saving my notes for the lead."), "tool_calls": [("write_file", {
                "path": "notes/competitors.md",
                "content": f"# Competitors\n\n- Beta Insights: the five largest makers hold 58 percent of the market "
                           f"[{nums[0]}].\n- Delta Heat: 47 percent, counting installer brands [{nums[-1]}].\n"})]}
        return _say(f"The five largest makers hold 47 to 58 percent of the market, depending on who counts [{nums[0]}] "
                    f"[{nums[-1]}]. Notes are in notes/competitors.md.")
    if "fetch_url" not in done:
        return call("fetch_url", url=url)
    n = _cite((results_of(msgs, "fetch_url") or [""])[-1])
    claim = text.split(". ")[0] + "."
    if "record_finding" not in done:
        return call("record_finding", claim=claim, status="verified" if (key == "alpha" and n) else "assumption",
                    confidence=0.8, sources=[n] if n else [])
    return _say(f"{title}: {claim[:-1]} [{n}].")


# ---- the lead -------------------------------------------------------------------------------------------------------------
def source_numbers(msgs: list[dict]) -> dict[str, int]:
    nums: dict[str, int] = {}
    for r in results_of(msgs, "list_sources"):
        for k, (_u, title, _t) in {**SITES, **SITES_EXTRA}.items():
            m = re.search(r"\[(\d+)\] " + re.escape(title), r)
            if m:
                nums[k] = int(m.group(1))
    return nums


def web_lead(turn: int, msgs: list[dict], tools: list[str]) -> dict:
    """The lead of every untagged message, and of a [[slow]] one (see the module docstring)."""
    slow = tag_of(msgs) == "slow"
    return _slow(_web_lead(msgs, tools, slow), slow)


def _web_lead(msgs: list[dict], tools: list[str], slow: bool) -> dict:
    mode = mode_of(msgs)
    h = history(msgs)
    done = [n for (n, _a, _r) in h]
    keys = ["alpha", "beta", "gamma"]
    if "plan_revise" in tools and "plan_revise" not in done and "spawn_agent" not in done:
        return {**_say("I will split this into three research questions, one researcher each, then compile a cited report with "
                       "every claim traced to its source.", delay=0.3,
                       reasoning="The question has three independent parts: the size of the market, who sells into it, and what "
                                 "the subsidies will do next year. Each can be researched on its own, so three researchers can "
                                 "work at the same time while I keep the plan and check that every claim has a source."),
                "tool_calls": [("plan_revise", {"notes": "One researcher per question; the lead compiles and checks the report.",
                                                "tasks": [{"key": k, "title": f"Research: {TOPIC[k]}", "role": "research",
                                                           "brief": f"[[web:{k}{':slow' if slow else ''}]] Find the European heat pump {TOPIC[k]} for "
                                                                    "2026 and record what you find with its sources."}
                                                          for k in keys]})]}
    if "wait_for" not in done:
        return call("wait_for")
    if "list_sources" not in done:
        return call("list_sources")
    nums = source_numbers(msgs)
    if "record_finding" in tools and "record_finding" not in done:
        return call("record_finding", claim="Installer capacity for a 2027 launch is not known yet.", status="open",
                    confidence=0.3, sources=[])
    if mode != "ask" and "write_file" not in done:
        return {**_say("Writing the working files into the workspace."),
                "tool_calls": [("write_file", {"path": "data/market.csv", "content": MARKET_CSV}),
                               ("write_file", {"path": "README.md", "content": README}),
                               ("write_file", {"path": "chart.html", "content": CHART_HTML})]}
    if "run_command" in tools and "run_command" not in done:
        return call("run_command", command="python3 chart.py")
    ran = (results_of(msgs, "run_command") or [""])[-1]
    chart = "run_command" in done and not _denied(ran)
    pubs = [a.get("kind") for (n, a, _r) in h if n == "publish_artifact"]
    if chart and "chart" not in pubs:
        if mode != "ask":
            return call("publish_artifact", title="Market by segment, 2026", kind="chart", path="chart.html")
        return call("publish_artifact", title="Market by segment, 2026", kind="chart", content=CHART_HTML, mime="text/html")
    if "compile_report" not in done:
        lead_in = "" if chart else "Writing the report without the chart, as you asked. "
        secs = [{"heading": "Method", "markdown": "Three researchers read the sources below in parallel; every claim cites its "
                                                   "source number."}]
        secs += [{"heading": TOPIC[k].capitalize(), "markdown": SITES[k][2].split(". ")[0] + f" [{nums[k]}]."}
                 for k in keys if k in nums]
        return {**_say(lead_in + "Compiling the report."), "tool_calls": [("compile_report", {"title": base.REPORT_TITLE,
                                                                                              "sections": secs})]}
    if "report" not in pubs:
        m = re.search(r"Report id: ([0-9a-f]+)", results_of(msgs, "compile_report")[-1])
        return call("publish_artifact", title=base.REPORT_TITLE, kind="report", report_id=m.group(1) if m else "")
    a, b, d, g = (nums.get(k, 1) for k in ("alpha", "beta", "delta", "gamma"))
    return _say("## European heat pumps 2026\n\n"
                "| Question | Answer | Sources |\n|---|---|---|\n"
                f"| Market size | 14.2 billion euros, up 9 percent | [{a}] |\n"
                f"| Five largest makers | 47 to 58 percent of sales | [{b}] [{d}] |\n"
                f"| Subsidies in 2027 | likely down by a fifth | [{g}] |\n\n"
                f"Poland and Italy grew fastest [{a}]. The full report \"{base.REPORT_TITLE}\" is published as an artifact.",
                reasoning="All three questions are answered; the table cites every source.")


# ---- [[watch]]: agents that can be watched -----------------------------------------------------------------------------------
WATCH_DELAY = 0.09
WATCH_THOUGHTS = {
    "lead": "Two parts stand out here. The page needs a clear table of the three segments, and every number in it has to be "
            "checked against the source before anyone reads it. These do not depend on each other, so two helpers can work at "
            "the same time while I wait for both results and compare them.",
    "page": "The reader wants the total first. I will open with the market size, then the three segments from largest to "
            "smallest, and keep the styling plain so the numbers are easy to scan on a phone as well as on a desktop screen.",
    "check": "The segments should add up to the total. Nine point one plus three point six plus one point five makes fourteen "
             "point two, which matches. The shares need the same check before I can write that the table is consistent.",
}


def watch_lead(turn: int, msgs: list[dict], tools: list[str]) -> dict:
    done = [n for (n, _a, _r) in history(msgs)]
    if "spawn_agent" not in done:
        return {"content": "I will start two helpers.", "word_delay": WATCH_DELAY, "reasoning": WATCH_THOUGHTS["lead"],
                "tool_calls": [("spawn_agent", {"title": "Write the page", "brief": "[[watch:page]] Write the page.", "role": "coding"}),
                               ("spawn_agent", {"title": "Check the numbers", "brief": "[[watch:check]] Check the numbers."})]}
    if "wait_for" not in done:
        return call("wait_for")
    return _say("The page is written and its numbers are checked.")


def watch_sub(turn: int, msgs: list[dict], tools: list[str]) -> dict:
    key = tag_of(msgs).split(":")[1]
    n = sum(1 for (name, _a, _r) in history(msgs) if name == "write_file")
    if n < 3:
        path = f"site/index-{n + 1}.html" if key == "page" else f"notes/check-{n + 1}.md"
        body = CHART_HTML if key == "page" else "# Check\n\n" + "- the segments add up to 14.2 billion euros\n" * 8
        return {"content": "", "word_delay": WATCH_DELAY, "reasoning": WATCH_THOUGHTS[key], "arg_pieces": 60,
                "tool_calls": [("write_file", {"path": path, "content": body})]}
    return _say("The page is written." if key == "page" else "The numbers are consistent.")


# ---- [[markdown]]: a Markdown note that is written, read back and edited (tool rows at phone width) ---------------------------
# The lead writes one long note (headings, bold, a list, a wide table, a line of raw HTML), reads it back with read_file, and
# edits one line with edit_file. The tag is only ever matched exactly ("markdown"), so no other scenario can start it.
MARKDOWN_PATH = "notes/research-notes.md"
MARKDOWN_NOTE = "\n".join([
    "# Research notes", "", "Review state: draft", "",
    "**Key figures** for the lead:", "",
    "- Market size: 14.2 billion euros in 2026",
    "- Growth: about 9 percent a year",
    "- Share of air-to-water systems: 71 percent", "",
    "| " + " | ".join(f"Column {i}" for i in range(1, 13)) + " |",
    "| " + " | ".join("---" for _ in range(12)) + " |",
    "| " + " | ".join(f"{i * 1.5:.1f}" for i in range(1, 13)) + " |", "",
    '<span class="raw">Raw HTML written by a model stays text</span>', "",
] + [line for n in range(1, 41) for line in (
    f"Section {n}: a paragraph of notes with **bold** words, so that the file is longer than the tool row shows at once.", "")]) + "\n"


def markdown_lead(turn: int, msgs: list[dict], tools: list[str]) -> dict:
    done = [n for (n, _a, _r) in history(msgs)]
    if "write_file" not in done:
        return call("write_file", path=MARKDOWN_PATH, content=MARKDOWN_NOTE)
    if "read_file" not in done:
        return call("read_file", path=MARKDOWN_PATH)
    if "edit_file" not in done:
        return call("edit_file", path=MARKDOWN_PATH, old_text="Review state: draft", new_text="Review state: reviewed")
    return _say("The notes are written, read back and marked reviewed in notes/research-notes.md.")


# ---- [[livemd]]: an answer whose Markdown arrives one character at a time ------------------------------------------------------
# The server sends live text at most every 0.1 s, so a character takes a little longer than that and each one is its own step on
# the page. Not scaled by --speed. web/e2e_work2/look-10.spec.ts knows these two texts.
LIVE_MD_DELAY = 0.12
LIVE_MD_THOUGHT = "**Step 1**Check x**2 first."
LIVE_MD_ANSWER = "\n".join(["## Key *findings*", "", "**Step 1**Do this, then **sell more**.", "",
                            "* Keep x**2 and 2*a*b", "* Keep `**code**` too", ""])


def live_markdown_lead(turn: int, msgs: list[dict], tools: list[str]) -> dict:
    return {"content": LIVE_MD_ANSWER, "reasoning": LIVE_MD_THOUGHT, "chars": True, "word_delay": LIVE_MD_DELAY}


def simple_lead(turn: int, msgs: list[dict], tools: list[str]) -> dict:
    """[[simple]]: direct conversational answer with math, nested lists, code and inline <think> tags (never leaked)."""
    return _say(
        "<think>INTERNAL_PRIVATE_CHAIN_NEVER_SHOW</think>"
        "## Gaussian Integral & Complexity\n\n"
        "For inline energy $E = mc^2$, the closed-form Gaussian integral is:\n\n"
        "$$\n\\int_0^\\infty e^{-x^2}\\,dx = \\frac{\\sqrt{\\pi}}{2}\n$$\n\n"
        "- Primary properties:\n"
        "  - Converges rapidly for $x > 3$\n"
        "  - Keeps currency like $10 to $20 untouched\n\n"
        "```python\ndef gaussian(x: float) -> float:\n    return 2.718281828 ** (-(x * x))\n```\n",
        reasoning="PRIVATE_REASONING_FIELD_NEVER_SHOW",
    )


def repo_lead(turn: int, msgs: list[dict], tools: list[str]) -> dict:
    """[[repo]]: repository inspection, tool failure recovery, code modification and automated testing."""
    done = [n for (n, _a, _r) in history(msgs)]
    if "list_files" not in done:
        return call("list_files")
    if done.count("read_file") == 0:
        return call("read_file", path="missing_config.toml")  # deliberate tool error -> agent recovers cleanly
    if "write_file" not in done:
        return call("write_file", path="src/calc.py", content="def add(a: int, b: int) -> int:\n    return a + b\n")
    if "edit_file" not in done:
        return call("edit_file", path="src/calc.py", old_text="return a + b", new_text="return int(a) + int(b)")
    if "run_command" not in done:
        return call("run_command", command="pytest -q tests/")
    return _say("Inspected the workspace, recovered from missing `missing_config.toml`, updated `src/calc.py`, and ran `pytest -q tests/`.")


def deliverables_lead(turn: int, msgs: list[dict], tools: list[str]) -> dict:
    """[[deliverables]]: progressive section publishing + DOCX, XLSX and PPTX artifact generation."""
    done = [n for (n, _a, _r) in history(msgs)]
    if "publish_section" in tools and "publish_section" not in done:
        return call("publish_section", heading="Executive Summary", content="Preparing the three board deliverables now.")
    if "create_document" not in done:
        return call("create_document", title="Q4 Executive Brief", path="deliverables/brief.docx",
                    blocks=[{"type": "heading", "text": "Overview", "level": 1},
                            {"type": "paragraph", "text": "ARR reached 4.2M EUR with 99.98% uptime."}])
    if "create_spreadsheet" not in done:
        return call("create_spreadsheet", title="Q4 Financial Model", path="deliverables/model.xlsx",
                    sheets={"Summary": [["Metric", "Q3", "Q4"], ["ARR", 3600000, 4200000]]})
    if "create_presentation" not in done:
        return call("create_presentation", title="Q4 Board Deck", path="deliverables/deck.pptx",
                    slides=[{"title": "Key Highlights", "bullets": ["ARR +16.7% QoQ", "Work 0.23.0 shipped"]}])
    return _say("Generated the Word brief, Excel financial model, and PowerPoint board deck.")


def install(script: base.Script) -> None:
    """Make `script` answer untagged messages with the web run and route [[web:<key>]] researchers."""
    script.on("", web_lead)
    script.on("slow", web_lead)
    script.on("watch", watch_lead)
    script.on("markdown", markdown_lead)
    script.on("livemd", live_markdown_lead)
    script.on("simple", simple_lead)
    script.on("repo", repo_lead)
    script.on("deliverables", deliverables_lead)
    for k in ("page", "check"):
        script.on(f"watch:{k}", watch_sub)
    for k in ("alpha", "beta", "gamma"):
        script.on(f"web:{k}", web_sub)
        script.on(f"web:{k}:slow", web_sub)


__all__ = ["install", "install_pages", "web_lead", "web_sub", "first_user", "calls", "markdown_lead", "MARKDOWN_NOTE", "MARKDOWN_PATH"]
