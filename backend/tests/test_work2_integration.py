"""Work 0.22.0 integration (workstream "integration-backend"): the REAL modules wired together, end to end through the HTTP API.

Real code: the engine (supervisor, runner, policy, events, core tools, routes), the model registry and client (modelcaps, llm)
over a real `llamacpp` backend row, profiles / projects / conversations / context packs / memory proposals, the research tools,
and execution.WorkhostClient (signed TLS). Only EXTERNAL services are doubles:
  * tests/fake_work2_router.py stands in for the Spark's llama.cpp router; its scripted mode answers every agent turn from
    tests/work2_script.py (a deterministic "model" that decides from the request, never from engine state);
  * tests/fake_workhost.py stands in for the Aurora workhost (real TLS with a throwaway CA, every HMAC signature verified by
    an independent implementation, commands on the host's own clock so they survive a Semechka restart).
The one injection is the workhost client: st.__dict__["work2_exec"/"work2_research"] = a real WorkhostClient for the fake host
(tests/work2_env.py). Nothing else is replaced.
"""
from __future__ import annotations

import ast
import json
import re
import threading
import time
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select, text

from semechka.work import deps2, engine, journal, modelcaps
from semechka.work.models import WkAgent, WkEvent, WkExecSession, WkSource, WkToolCall, WorkPackLog, WorkProject

from . import fake_embed
from . import fake_work2_router as fr
from . import fake_workhost as fwh
from . import work2_env as env
from . import work2_script as ws
from .conftest import PW, Api, Server, _free_port, make_user
from .work2_fakes import LoopThread, wait_until

BASE = "/api/work/v2"
EMAIL = "owner@example.test"
TERMINAL = ("succeeded", "partial_success", "failed", "cancelled")


# ---------------------------------------------------------------------------------------------------------------------------
# The install
# ---------------------------------------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def router_url():
    srv = Server(fr.app, _free_port())
    srv.start()
    yield f"http://127.0.0.1:{srv.port}/v1"
    srv.stop()


@pytest.fixture(scope="module")
def embed_url():
    srv = Server(fake_embed.app, _free_port())
    srv.start()
    yield f"http://127.0.0.1:{srv.port}"
    srv.stop()


@pytest.fixture
def host(tmp_path):
    d = tmp_path / "workhost"
    d.mkdir()
    h = fwh.serve(d)
    ws.install_pages(h.fake)
    yield h
    h.stop()


class WI:
    """Handles for one test: the signed-in owner (HTTP API), the fake router script, the fake host and the supervisor."""

    def __init__(self, api: Api, st, loop: LoopThread, host, script: ws.Script):
        self.api, self.st, self.loop, self.host, self.script = api, st, loop, host, script
        self.fake = host.fake

    # ---- supervisor --------------------------------------------------------------------------------------------------
    def start(self):
        return self.loop.run(engine.start(self.st))

    def stop(self):
        if engine.get(self.st) is not None:
            self.loop.run(engine.stop(self.st))

    def crash(self):
        """A killed process: the supervisor stops without its drain write (rows stay 'running' under its boot id)."""
        sup = engine.get(self.st)
        self.loop.run(sup.crash())
        del self.st.__dict__["work2_supervisor"]

    # ---- API -------------------------------------------------------------------------------------------------------------
    def ok(self, r, status=200):
        assert r.status_code == status, f"{r.request.method} {r.request.url} -> {r.status_code} {r.text[:800]}"
        return r.json() if r.headers.get("content-type", "").startswith("application/json") else r

    def get(self, path, **kw):
        return self.ok(self.api.get(BASE + path, **kw))

    def post(self, path, body=None, **kw):
        return self.ok(self.api.post(BASE + path, json=body if body is not None else {}, **kw))

    def patch(self, path, body):
        return self.ok(self.api.patch(BASE + path, json=body))

    def profile(self, name, **kw):
        # 0.22.1: runs get the administrator's mode (work2.max_mode), not the profile's; a test's mode is set there.
        if kw.get("permission_mode"):
            env.enable_work(self.api, max_mode=kw["permission_mode"])
        return self.post("/profiles", {"name": name, **kw})

    def project(self, pid, name, **kw):
        return self.post(f"/profiles/{pid}/projects", {"name": name, **kw})

    def conversation(self, pid, prj=None):
        return self.post("/conversations", {"profile_id": pid, "project_id": prj})

    def send(self, cid, text_, **kw):
        return self.post(f"/conversations/{cid}/messages", {"text": text_, **kw})

    def run(self, rid):
        return self.get(f"/runs/{rid}")

    def wait_run(self, rid, timeout=120.0, statuses=TERMINAL):
        return wait_until(lambda: (lambda v: v if v["status"] in statuses else None)(self.run(rid)), timeout, 0.1,
                          what=f"run {rid} in {statuses}")

    def approvals(self, rid):
        return self.run(rid)["approvals"]

    def decide(self, tcid, decision, note=""):
        return self.post(f"/tool_calls/{tcid}/decision", {"decision": decision, "note": note})

    def messages(self, cid):
        return self.get(f"/conversations/{cid}/messages")

    # ---- database (read only) ---------------------------------------------------------------------------------------------
    def db(self, fn):
        with self.st.db.session() as s:
            out = fn(s)
            s.expunge_all()
            return out

    def rows(self, model, *where, order=None):
        def q(s):
            stmt = select(model).where(*where)
            if order is not None:
                stmt = stmt.order_by(order)
            return list(s.execute(stmt).scalars())
        return self.db(q)

    def agents(self, rid):
        return self.rows(WkAgent, WkAgent.run_id == rid, order=WkAgent.created_at)

    def calls(self, rid, tool=None):
        return [c for c in self.rows(WkToolCall, WkToolCall.run_id == rid, order=WkToolCall.created_at)
                if tool is None or c.tool == tool]

    def started(self, needle=""):
        return [x for x in self.fake.started if needle in (x["shell"] or " ".join(x["argv"] or []))]

    def events(self, rid, since=0, headers=None):
        """The run's SSE stream read to its end (the run must be finished: the server closes it with ': end')."""
        out = []
        with self.api.c.stream("GET", f"{BASE}/runs/{rid}/events?since={since}", headers=headers or {}) as r:
            assert r.status_code == 200, r.read()
            out = parse_sse(r.iter_lines())
        return out


def parse_sse(lines) -> list[dict]:
    out, ev, data, eid = [], None, None, None
    for line in lines:
        if line.startswith("event: "):
            ev = line[7:]
        elif line.startswith("data: "):
            data = json.loads(line[6:])
        elif line.startswith("id: "):
            eid = int(line[4:])
        elif line == "" and ev:
            out.append({"event": ev, "id": eid, **(data or {})})
            ev, data, eid = None, None, None
    return out


@pytest.fixture
def wi(app, st, tmp_path, router_url, host):
    fr.reset(loaded=env.MODELS)
    script = ws.Script()
    fr.SCRIPT["fn"] = script
    api = Api(app)
    env.complete_setup(api, st, router_url, fr.KEY, env.write_spark_llm(tmp_path / "spark-llm"), email=EMAIL, password=PW)
    env.enable_work(api)
    modelcaps._cache(st).clear()
    env.attach_workhost(st, host)
    loop = LoopThread()
    h = WI(api, st, loop, host, script)
    h.start()
    try:
        yield h
    finally:
        try:
            h.stop()
        finally:
            loop.close()
            fr.reset()


def research_setup(wi, mode="auto", name="Market research"):
    p = wi.profile(name, permission_mode=mode, instructions="Cite every factual claim with its source number.")
    prj = wi.project(p["id"], "Heat pumps", brief="Size up the European heat pump market for a 2027 launch.")
    c = wi.conversation(p["id"], prj["id"])
    return p, prj, c


# ---------------------------------------------------------------------------------------------------------------------------
# a) profile > project > conversation: a multi-agent research run with citations and an artifact
# ---------------------------------------------------------------------------------------------------------------------------

def test_research_run_lead_two_concurrent_researchers_cited_report_and_artifact(wi):
    p, prj, c = research_setup(wi)
    out = wi.send(c["id"], "[[research]] Research the European heat pump market in 2026: size and competitors, with sources.",
                  client_msg_id="m-1")
    assert out["delivered"] == "new_run"
    rid = out["run_id"]
    run = wi.wait_run(rid)
    assert run["status"] == "succeeded", run

    # the agent tree: a lead and two research subagents that ran at the same time
    ags = wi.agents(rid)
    lead = [a for a in ags if a.parent_agent_id is None]
    subs = [a for a in ags if a.parent_agent_id is not None]
    assert len(lead) == 1 and len(subs) == 2, [(a.role, a.title, a.status) for a in ags]
    assert all(a.status == "succeeded" and a.depth == 1 and a.role == "research" and a.parent_agent_id == lead[0].id for a in subs)
    assert max(a.started_at for a in subs) < min(a.finished_at for a in subs), "the two researchers did not overlap"
    turns = {k: [x["t"] for x in wi.script.calls_for(f"sub:{k}")] for k in ("alpha", "beta")}
    assert min(turns["beta"]) < max(turns["alpha"]) and min(turns["alpha"]) < max(turns["beta"])   # model turns interleave
    assert {a.model_id for a in ags} and all(a.model_id for a in ags)        # chosen by the real registry
    assert run["counters"]["agents"] == 3 == run["used_agents"]
    assert run["used_tokens_in"] > 0 and all(a_["used_tokens_in"] > 0 and a_["used_model_calls"] > 0 for a_ in run["agents"])

    # the web work went through the real research tools to the (fake) workhost
    assert len(wi.fake.searches) == 2 and all("heat pump" in q for q in wi.fake.searches)
    read = [u for u in wi.fake.fetches if not u.endswith("/robots.txt")]
    assert sorted(read) == sorted([ws.SITES["alpha"][0], ws.SITES["beta"][0]])

    # sources: URL, retrieval time, hash and a citation number each
    srcs = wi.rows(WkSource, WkSource.run_id == rid)
    assert len(srcs) == 2
    for x in srcs:
        assert x.url.startswith("https://") and x.retrieved_at > 0 and len(x.content_sha256) == 64
        assert isinstance((x.meta or {}).get("n"), int) and x.project_id == prj["id"] and x.profile_id == p["id"]
    by_n = {x.meta["n"]: x for x in srcs}
    assert sorted(by_n) == [1, 2]
    api_srcs = wi.get(f"/projects/{prj['id']}/sources")
    assert {s_["id"] for s_ in api_srcs} == {x.id for x in srcs} and all(s_["retrieved_at"] for s_ in api_srcs)
    assert {s_["n"] for s_ in api_srcs} == {1, 2} and {s_["agent_id"] for s_ in api_srcs} == {a.id for a in subs}

    # findings recorded by each researcher, verified against their source
    finds = wi.get(f"/projects/{prj['id']}/findings")
    assert len(finds) == 2 and {f["status"] for f in finds} == {"verified"}
    assert {sid for f in finds for sid in f["source_ids"]} == {x.id for x in srcs}

    # the compiled report, published as an artifact, downloads with its bibliography
    arts = wi.get(f"/projects/{prj['id']}/artifacts")
    assert [a["title"] for a in arts] == [ws.REPORT_TITLE] and arts[0]["kind"] == "report"
    body = wi.api.get(f"{BASE}/artifacts/{arts[0]['id']}/content")
    assert body.status_code == 200
    md = body.text
    assert md.startswith(f"# {ws.REPORT_TITLE}") and "## Sources" in md
    for n, x in by_n.items():
        assert f"[{n}]" in md and x.url in md and "retrieved" in md

    # the person's answer: [n] citations that resolve to wk_sources rows with URL + retrieval time
    msgs = wi.messages(c["id"])
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    final = msgs[-1]
    assert final["content"] == final["text"] and "14.2 billion euros" in final["content"] and final["run_id"] == rid
    cited = {int(n) for n in re.findall(r"\[(\d+)\]", final["content"])}
    assert cited == {1, 2}
    assert sorted(x["n"] for x in final["citations"]) == [1, 2]
    for cit in final["citations"]:
        src = by_n[cit["n"]]
        assert cit["source_id"] == src.id and cit["url"] == src.final_url and src.retrieved_at > 0

    # the terminal check ran on the host exactly once, in the run's own container session
    assert [x["shell"] for x in wi.started()] == [ws.CHECK_COMMAND]
    sess = wi.rows(WkExecSession, WkExecSession.run_id == rid)
    assert {x.kind for x in sess} == {"work"} and all(x.backend == "aurora" for x in sess)
    wait_until(lambda: all(x.state == "closed" for x in wi.rows(WkExecSession, WkExecSession.run_id == rid)), 20,
               what="the run's container session closed")
    wait_until(lambda: sess[0].remote_id in wi.fake.closed, 20, what="the host closed the run's session")   # the close is a background call

    # the durable timeline has every event type the web folds
    types = {e.type for e in wi.rows(WkEvent, WkEvent.run_id == rid)}
    for t in ("run_status", "agent_started", "agent_finished", "step", "tool_call", "tool_result", "source_added",
              "artifact_added", "message", "task_status"):
        assert t in types, t
    # the project's run list (the web's history view)
    listed = wi.get(f"/projects/{prj['id']}/runs")
    assert [r_["id"] for r_ in listed["runs"]] == [rid] and listed["runs"][0]["status"] == "succeeded"


def test_project_runs_are_owner_scoped(wi, app):
    """GET /projects/{prj}/runs: {"runs": [...]} of that project only; 401 without a session; 404 for another person."""
    p = wi.profile("Lister", permission_mode="auto")
    prj, other_prj = wi.project(p["id"], "One"), wi.project(p["id"], "Two")
    wi.script.on("hi", lambda t, m, tools: ws.say("hello"))
    r1 = wi.send(wi.conversation(p["id"], prj["id"])["id"], "[[hi]] one", strategy="single_agent")["run_id"]
    r2 = wi.send(wi.conversation(p["id"], other_prj["id"])["id"], "[[hi]] two", strategy="single_agent")["run_id"]
    standalone = wi.send(wi.conversation(p["id"])["id"], "[[hi]] three", strategy="single_agent")["run_id"]
    for r_ in (r1, r2, standalone):
        wi.wait_run(r_)
    assert [x["id"] for x in wi.get(f"/projects/{prj['id']}/runs")["runs"]] == [r1]
    assert [x["id"] for x in wi.get(f"/projects/{other_prj['id']}/runs")["runs"]] == [r2]
    assert wi.get(f"/projects/{prj['id']}/runs", params={"active": 1})["runs"] == []
    anon = Api(app)
    assert anon.get(f"{BASE}/projects/{prj['id']}/runs").status_code == 401
    bob = make_user(wi.api, app, "bob@example.test", role="platform_admin")
    r = bob.get(f"{BASE}/projects/{prj['id']}/runs")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "not_found"
    assert wi.api.get(f"{BASE}/projects/wpj_nope/runs").status_code == 404


# ---------------------------------------------------------------------------------------------------------------------------
# b) project memory reaches the next conversation; another profile never does
# ---------------------------------------------------------------------------------------------------------------------------

def test_second_conversation_gets_the_project_context_and_never_another_profiles(wi):
    a = wi.profile("Northwind", permission_mode="auto", instructions="Answer for the Northwind launch team.")
    b = wi.profile("Southwind", permission_mode="auto", instructions="Southwind-only rule: zebra-violet-77.")
    prj = wi.project(a["id"], "Tampere pilot", brief="Pilot brief: the pilot city is Tampere, 40 households.")
    # conversation 1: the agent proposes a decision; the person accepts it
    c1 = wi.conversation(a["id"], prj["id"])
    wi.script.on("decide", lambda t, m, tools: ws.call("propose_decision", title="List price",
                                                       decision="The pilot list price is 129 euros per month.",
                                                       rationale="Matches the competitor survey.") if t == 0
                 else ws.say("I proposed the list price as a decision."))
    r1 = wi.send(c1["id"], "[[decide]] Settle the pilot list price.", strategy="single_agent")["run_id"]
    assert wi.wait_run(r1)["status"] == "succeeded"
    decs = wi.get(f"/projects/{prj['id']}/decisions")
    assert len(decs) == 1 and decs[0]["status"] == "proposed"
    wi.patch(f"/decisions/{decs[0]['id']}", {"status": "active"})
    note = wi.post(f"/projects/{prj['id']}/knowledge", {"title": "Pilot households",
                                                         "text": "Tampere pilot households heat with ground-source heat pumps."})
    # profile B: a memory and a note with the very same keywords (they would match if isolation failed)
    bmem = wi.post(f"/profiles/{b['id']}/memories", {"text": "Southwind remembers walrus-orange-91 about the Tampere pilot.",
                                                     "kind": "fact"})
    wi.patch(f"/memories/{bmem['id']}", {"status": "active"})
    bnote = wi.post(f"/profiles/{b['id']}/knowledge", {"title": "Southwind pilot",
                                                       "text": "Tampere pilot households heat pumps walrus-orange-91."})

    # conversation 2 in A's project
    c2 = wi.conversation(a["id"], prj["id"])
    wi.script.on("recall", lambda t, m, tools: ws.say("Tampere, 129 euros per month."))
    r2 = wi.send(c2["id"], "[[recall]] What are the pilot city, the list price and the households' heating for the Tampere "
                           "pilot?", strategy="single_agent")["run_id"]
    assert wi.wait_run(r2)["status"] == "succeeded"
    packs = wi.rows(WorkPackLog, WorkPackLog.run_id == r2)
    assert packs, "no context pack was logged"
    items = [(i["kind"], i["ref"]) for pk in packs for i in pk.items]
    kinds = {k for k, _ in items}
    assert {"project_brief", "decision", "knowledge", "profile_instructions"} <= kinds, items
    assert ("decision", decs[0]["id"]) in items and ("project_brief", prj["id"]) in items
    assert all(pk.profile_id == a["id"] and pk.project_id == prj["id"] for pk in packs)
    system = next(x["system"] for x in wi.script.calls_for("recall"))
    assert "Tampere, 40 households" in system and "129 euros per month" in system and "ground-source" in system
    # nothing of profile B, by id or by text, in any of A's packs or prompts
    b_refs = {b["id"], bmem["id"], bnote["id"]}
    all_a_items = [(i["kind"], i["ref"]) for pk in wi.rows(WorkPackLog, WorkPackLog.profile_id == a["id"]) for i in pk.items]
    assert not {ref for _k, ref in all_a_items} & b_refs
    assert not wi.rows(WorkPackLog, WorkPackLog.profile_id == b["id"])
    for sys_ in wi.script.systems():
        assert "walrus-orange-91" not in sys_ and "zebra-violet-77" not in sys_
    assert note["id"] not in b_refs


# ---------------------------------------------------------------------------------------------------------------------------
# c) permission modes on the real host
# ---------------------------------------------------------------------------------------------------------------------------

def test_ask_mode_approve_runs_on_the_host_deny_refuses_and_a_subagent_stays_in_ask(wi):
    p = wi.profile("Careful", permission_mode="ask")
    c = wi.conversation(p["id"])

    def lead(t, m, tools):
        done = [n for n, _a, _r in ws.history(m)]
        if "run_command" not in done:
            return ws.call("run_command", command="echo approved-command")
        if done.count("run_command") == 1:
            return ws.call("run_command", command="echo denied-command")
        if "spawn_agent" not in done:
            return ws.call("spawn_agent", title="Helper", brief="[[kid]] run the check", mode="full")
        if "wait_for" not in done:
            return ws.call("wait_for")
        return ws.say("Done: " + " | ".join(r for _n, _a, r in ws.history(m))[:600])
    kid_seen = []

    def kid(t, m, tools):
        kid_seen.append(list(tools))
        if t == 0:
            return ws.call("run_command", command="echo kid-command")
        return ws.say("kid finished: " + ws.tool_results(m)[-1][:200])
    wi.script.on("ask", lead)
    wi.script.on("kid", kid)
    rid = wi.send(c["id"], "[[ask]] run two commands, then delegate one")["run_id"]
    first = wait_until(lambda: wi.approvals(rid), 60, 0.1, what="first approval")[0]
    assert first["tool"] == "run_command" and first["effect"] == "exec"
    assert not wi.started(), "a command ran before it was approved"
    wi.decide(first["id"], "approve")
    wait_until(lambda: wi.started("approved-command"), 30, what="the approved command on the host")
    second = wait_until(lambda: [x for x in wi.approvals(rid) if x["id"] != first["id"]], 60, 0.1, what="second approval")[0]
    wi.decide(second["id"], "deny", "not this one")
    # the subagent asked for Full but runs in Ask: its command waits for approval as well
    third = wait_until(lambda: [x for x in wi.approvals(rid) if x["id"] not in (first["id"], second["id"])], 60, 0.1,
                       what="the subagent's approval")[0]
    # "Helper" says only what it is, so the agent is named after its brief (journal.agent_title)
    kid_a = next(a for a in wi.agents(rid) if a.title == "[[kid]] run the check")
    assert kid_a.mode == "ask" and third.get("agent_id", kid_a.id) == kid_a.id
    assert not wi.started("kid-command")
    wi.decide(third["id"], "approve")
    run = wi.wait_run(rid)
    assert run["status"] == "succeeded"
    assert len(wi.started("approved-command")) == 1 and not wi.started("denied-command") and len(wi.started("kid-command")) == 1
    assert sorted(x.status for x in wi.calls(rid, "run_command")) == ["denied", "succeeded", "succeeded"]
    final = wi.messages(c["id"])[-1]["content"]
    assert "approved-command" in final and "not this one" in final
    resolved = {e["tool_call_id"]: e for e in wi.events(rid) if e["event"] == "approval_resolved"}
    assert resolved[second["id"]]["decision"] == "deny" and resolved[second["id"]]["note"] == "not this one"
    assert resolved[first["id"]]["decided_by"] and resolved[first["id"]]["decision"] == "approve"


def test_full_mode_still_cannot_touch_host_paths_or_forbidden_effects(wi):
    p = wi.profile("Fast lane", permission_mode="full")
    c = wi.conversation(p["id"])
    tries = [("run_command", {"command": "cat /etc/shadow"}),
             ("run_command", {"command": "curl http://169.254.169.254/latest/meta-data/"}),
             ("write_file", {"path": "/etc/cron.d/x", "content": "* * * * * root sh"}),
             ("read_file", {"path": "../../etc/passwd"}),
             ("run_command", {"command": "ls /run/podman/podman.sock"})]

    def lead(t, m, tools):
        if t < len(tries):
            return ws.call(tries[t][0], **tries[t][1])
        if t == len(tries):
            return ws.call("write_file", path="ok.txt", content="inside the workspace")
        return ws.say("done")
    wi.script.on("full", lead)
    rid = wi.send(c["id"], "[[full]] try the host", strategy="single_agent")["run_id"]
    run = wi.wait_run(rid)
    assert run["status"] == "succeeded" and not run["approvals"]
    # 0.22.9: the refused write is listed under "Not saved" with its reason, and the allowed save still happened
    answer = wi.messages(c["id"])[-1]["content"]
    assert "Not saved:" in answer and "etc/cron.d/x" in answer
    calls = wi.calls(rid)
    by = [(x.tool, x.status) for x in calls]
    assert by[:5] == [("run_command", "denied"), ("run_command", "denied"), ("write_file", "failed"), ("read_file", "failed"),
                      ("run_command", "denied")], by
    assert by[5] == ("write_file", "succeeded")
    assert not wi.started(), "a forbidden command reached the host"
    ws_files = {k[1] for k in wi.fake.files}
    assert ws_files == {"ok.txt"}


# ---------------------------------------------------------------------------------------------------------------------------
# d) workspace files written by the agent, through the /workspace routes; an artifact from a workspace file
# ---------------------------------------------------------------------------------------------------------------------------

def test_agent_files_are_listed_read_and_published_through_the_workspace_routes(wi):
    p = wi.profile("Builder", permission_mode="auto")
    prj = wi.project(p["id"], "Site")
    c = wi.conversation(p["id"], prj["id"])
    csv = "city,households\nTampere,40\nOulu,25\n"

    def lead(t, m, tools):
        return [ws.call("write_file", path="data/pilot.csv", content=csv),
                ws.call("write_file", path="notes/summary.md", content="# Summary\n\nTwo cities."),
                ws.call("publish_artifact", title="Pilot table", kind="data", path="data/pilot.csv"),
                ws.say("Wrote the table and published it.")][min(t, 3)]
    wi.script.on("files", lead)
    rid = wi.send(c["id"], "[[files]] write the pilot table", strategy="single_agent")["run_id"]
    assert wi.wait_run(rid)["status"] == "succeeded"
    base = f"/projects/{prj['id']}/workspace"
    top = wi.get(f"{base}/tree")
    assert [(e["path"], e["kind"]) for e in top["entries"]] == [("data", "dir"), ("notes", "dir")]
    deep = wi.get(f"{base}/tree", params={"depth": 3})
    assert {e["path"] for e in deep["entries"] if e["kind"] == "file"} == {"data/pilot.csv", "notes/summary.md"}
    sub = wi.get(f"{base}/tree", params={"path": "data"})
    assert [e["path"] for e in sub["entries"]] == ["data/pilot.csv"] and sub["entries"][0]["size"] == len(csv)
    f = wi.api.get(f"{BASE}{base}/file", params={"path": "data/pilot.csv"})
    assert f.status_code == 200 and f.content == csv.encode() and "attachment" in f.headers["content-disposition"]
    assert wi.api.get(f"{BASE}{base}/file", params={"path": "data/missing.csv"}).status_code == 404
    assert wi.api.get(f"{BASE}{base}/tree", params={"path": "nowhere"}).status_code == 404
    assert wi.api.get(f"{BASE}{base}/file", params={"path": "../etc/passwd"}).status_code == 422
    # the person's upload lands in the same workspace the agent uses
    up = wi.api.put(f"{BASE}{base}/file", params={"path": "inbox/brief.txt"}, content=b"from the person")
    assert up.status_code == 200, up.text
    ws_id = wi.db(lambda s: s.get(WorkProject, prj["id"]).workspace_id)
    assert wi.fake.files[(ws_id, "inbox/brief.txt")] == b"from the person"
    assert wi.fake.files[(ws_id, "data/pilot.csv")] == csv.encode()
    # the artifact made from the workspace file downloads with the same bytes
    art = wi.get(f"/projects/{prj['id']}/artifacts")[0]
    assert art["title"] == "Pilot table" and art.get("workspace_path") in (None, "data/pilot.csv")
    dl = wi.api.get(f"{BASE}/artifacts/{art['id']}/content")
    assert dl.status_code == 200 and dl.content == csv.encode()
    meta = wi.get(f"/artifacts/{art['id']}")
    assert meta["id"] == art["id"] and meta["size"] == len(csv)
    # an attachment reaches the agent (not only the message list)
    wi.script.on("att", lambda t, m, tools: ws.say("I read the brief you attached."))
    r2 = wi.send(c["id"], "[[att]] use the brief I attached", strategy="single_agent",
                 attachments=[{"workspace_path": "/work/inbox/brief.txt", "title": "Brief", "evil": "x"}])["run_id"]
    assert wi.wait_run(r2)["status"] == "succeeded"
    assert "/work/inbox/brief.txt" in wi.script.calls_for("att")[0]["user"]
    m_ = [m for m in wi.messages(c["id"]) if m["role"] == "user"][-1]
    assert m_["attachments"] == [{"workspace_path": "inbox/brief.txt", "title": "Brief"}]
    assert m_["content"] == "[[att]] use the brief I attached"
    # the person's own terminal in the same workspace
    ex = wi.post(f"{base}/exec", {"command": "cat /work/data/pilot.csv"})
    with wi.api.c.stream("GET", f"{BASE}/exec/{ex['exec_id']}/stream") as r:
        frames = parse_sse(r.iter_lines())
    assert "".join(fr_["text"] for fr_ in frames if fr_["event"] == "stdout") == csv
    assert frames[-1]["event"] == "exit" and frames[-1]["exit_code"] == 0


# ---------------------------------------------------------------------------------------------------------------------------
# e) durability: a restart mid-run resumes without starting a command twice; cancel cleans up the host
# ---------------------------------------------------------------------------------------------------------------------------

def test_restart_mid_command_resumes_and_starts_the_command_once(wi):
    p = wi.profile("Durable", permission_mode="auto")
    c = wi.conversation(p["id"])

    def lead(t, m, tools):
        if t == 0:
            return ws.call("run_command", command="sleep 3 && echo long-job-finished")
        if t == 1:
            return ws.call("run_command", command="echo second-step")
        return ws.say("Both steps: " + " / ".join(r.split("--- stdout ---")[-1].split("---")[0].strip()
                                                    for r in ws.tool_results(m)))
    wi.script.on("durable", lead)
    rid = wi.send(c["id"], "[[durable]] run the long job", strategy="single_agent")["run_id"]
    wait_until(lambda: wi.started("long-job-finished"), 60, what="the long command started on the host")
    tc = wait_until(lambda: [x for x in wi.calls(rid, "run_command") if x.exec_handle], 20, what="exec handle stored")[0]
    assert tc.status == "running" and tc.exec_handle.startswith("aurora:")
    old_boot = engine.get(wi.st).boot_id
    wi.crash()                                     # killed mid-command: the host keeps running it
    time.sleep(0.5)
    sup = wi.start()                               # a fresh supervisor on the same database
    assert sup.boot_id != old_boot
    run = wi.wait_run(rid, timeout=90)
    assert run["status"] == "succeeded", run
    assert len(wi.started("long-job-finished")) == 1, wi.fake.started          # re-attached, never started twice
    assert len(wi.started("second-step")) == 1
    lead_a = next(a for a in wi.agents(rid) if a.parent_agent_id is None)
    assert lead_a.crash_count == 1
    final = wi.messages(c["id"])[-1]["content"]
    assert "long-job-finished" in final and "second-step" in final
    notices = [e for e in wi.events(rid) if e["event"] == "notice"]
    assert any(n.get("kind") == "service_restarted" for n in notices)


def test_graceful_restart_mid_run_keeps_the_command_and_finishes(wi):
    p = wi.profile("Drain", permission_mode="auto")
    c = wi.conversation(p["id"])
    wi.script.on("drain", lambda t, m, tools: ws.call("run_command", command="sleep 2 && echo drained-job") if t == 0
                 else ws.say("result: " + ws.tool_results(m)[-1][:300]))
    rid = wi.send(c["id"], "[[drain]] go", strategy="single_agent")["run_id"]
    wait_until(lambda: wi.started("drained-job"), 60, what="the command started")
    wait_until(lambda: [x for x in wi.calls(rid, "run_command") if x.exec_handle], 20, what="exec handle stored")
    wi.stop()                                      # graceful drain (a service restart)
    assert not wi.fake.cancelled, "a graceful stop must not kill container jobs"
    wi.start()
    assert wi.wait_run(rid, timeout=60)["status"] == "succeeded"
    assert len(wi.started("drained-job")) == 1
    assert "drained-job" in wi.messages(c["id"])[-1]["content"]


def test_cancel_stops_the_run_and_closes_its_exec_and_browser_sessions_on_the_host(wi):
    p = wi.profile("Stopper", permission_mode="full")
    prj = wi.project(p["id"], "Long")
    c = wi.conversation(p["id"], prj["id"])

    def lead(t, m, tools):
        if t == 0:
            return ws.call("spawn_agent", title="Browser", brief="[[browse]] open the alpha page and keep it open", role="research")
        if t == 1:
            return ws.call("run_command", command="sleep 60 && echo never")
        return ws.say("stopped")

    def browse(t, m, tools):
        if t == 0:
            return ws.call("browser_open", url=ws.SITES["alpha"][0])
        return ws.call("run_command", command="sleep 60 && echo browser-agent-never")
    wi.script.on("cancel", lead)
    wi.script.on("browse", browse)
    rid = wi.send(c["id"], "[[cancel]] long work")["run_id"]
    wait_until(lambda: wi.started("browser-agent-never") and wi.started("echo never"), 60, what="both long commands running")
    browsers = wi.get(f"/runs/{rid}/browser")
    assert len(browsers) == 1 and browsers[0]["url"] == ws.SITES["alpha"][0] and browsers[0]["state"] == "open"
    shot = wi.api.get(f"{BASE}/browser/{browsers[0]['id']}/screenshot", params={"live": 1})
    assert shot.status_code == 200 and shot.content.startswith(b"\x89PNG")
    bu = [e for e in wi.rows(WkEvent, WkEvent.run_id == rid) if e.type == "browser_update"]
    assert bu
    open_remote = {x.remote_id for x in wi.rows(WkExecSession, WkExecSession.run_id == rid)}
    assert len(open_remote) == 2                                  # the work container and the browser
    wi.post(f"/runs/{rid}/cancel")
    run = wi.wait_run(rid, timeout=60)
    assert run["status"] == "cancelled"
    started = {x["exec_id"] for x in wi.fake.started}
    wait_until(lambda: started <= set(wi.fake.cancelled), 30, what="every command cancelled on the host")
    assert not wi.fake.running(), "a command still runs on the host"
    wait_until(lambda: open_remote <= set(wi.fake.closed), 30, what="the run's sessions closed on the host")
    assert all(x.state == "closed" for x in wi.rows(WkExecSession, WkExecSession.run_id == rid))
    assert all(a.status == "cancelled" for a in wi.agents(rid))
    shown = [e for e in wi.events(rid) if e["event"] == "browser_update"]
    assert shown and all(e["browser_id"] == browsers[0]["id"] == e["session"]["id"] and e["id"] != browsers[0]["id"]
                         for e in shown)
    assert shown[0]["action"] == {"action": "goto", "url": ws.SITES["alpha"][0]}


# ---------------------------------------------------------------------------------------------------------------------------
# f) no SSE client needed; SSE resume with since / Last-Event-ID replays the rest (over a real HTTP server)
# ---------------------------------------------------------------------------------------------------------------------------

def test_run_finishes_with_no_client_and_sse_resumes_after_a_closed_tab(wi, app):
    p, prj, c = research_setup(wi)
    srv = Server(app, _free_port())
    srv.start()
    try:
        http = httpx.Client(base_url=f"http://127.0.0.1:{srv.port}", timeout=30)
        assert http.post("/api/auth/login", json={"email": EMAIL, "password": PW}).status_code == 200
        csrf = http.get("/api/me").json()["csrf"]
        r = http.post(f"{BASE}/conversations/{c['id']}/messages", headers={"x-csrf-token": csrf},
                      json={"text": "[[research]] research heat pumps with sources"})
        assert r.status_code == 200, r.text
        rid = r.json()["run_id"]
        # a tab follows the run for a few events, then is closed
        seen = []
        with http.stream("GET", f"{BASE}/runs/{rid}/events", params={"since": 0}) as resp:
            assert resp.status_code == 200
            buf = []
            for line in resp.iter_lines():
                buf.append(line)
                if line == "":
                    seen += parse_sse(buf)
                    buf = []
                    if len([e for e in seen if e["id"]]) >= 4:
                        break
        last = max(e["id"] for e in seen if e["id"])
        status_then = wi.run(rid)["status"]
        assert status_then not in TERMINAL, "the run finished before the tab closed; the test proves nothing"
        # nobody listens now; the run still finishes
        run = wi.wait_run(rid)
        assert run["status"] == "succeeded"
        everything = [e for e in wi.events(rid) if e["id"]]
        ids = [e["id"] for e in everything]
        assert ids == sorted(ids) and len(set(ids)) == len(ids)
        with http.stream("GET", f"{BASE}/runs/{rid}/events", headers={"Last-Event-ID": str(last)}) as resp:
            rest = [e for e in parse_sse(resp.iter_lines()) if e["id"]]
        assert [e["id"] for e in rest] == [i for i in ids if i > last]
        assert [e["id"] for e in seen if e["id"]] + [e["id"] for e in rest] == ids          # nothing lost, nothing twice
        with http.stream("GET", f"{BASE}/runs/{rid}/events", params={"since": ids[-3]}) as resp:
            tail = [e for e in parse_sse(resp.iter_lines()) if e["id"]]
        assert [e["id"] for e in tail] == ids[-2:]
        assert any(e["event"] == "message" for e in rest)
        http.close()
    finally:
        srv.stop()


# ---------------------------------------------------------------------------------------------------------------------------
# risk (i): no Work code waits on the network or a model while it holds the database write lock
# ---------------------------------------------------------------------------------------------------------------------------

class GateProbe:
    """A writer that takes the process-wide write gate every 25 ms and records how long it had to wait. If any code held a
    write transaction across a slow network call, the probe waits that long: exactly what Chat would feel on the live
    server."""

    def __init__(self, st):
        self.st, self.waits, self.stop_ = st, [], threading.Event()
        self.t = threading.Thread(target=self._run, daemon=True, name="gate-probe")

    def _run(self):
        while not self.stop_.is_set():
            t0 = time.monotonic()
            with self.st.db.session(write=True) as s:
                s.execute(text("SELECT 1"))
            self.waits.append((time.monotonic() - t0, time.time()))
            time.sleep(0.025)

    def __enter__(self):
        self.t.start()
        return self

    def __exit__(self, *exc):
        self.stop_.set()
        self.t.join(5)

    @property
    def worst(self) -> float:
        return max((w for w, _ in self.waits), default=0.0)


SLOW = 1.5     # seconds every external call takes in the write-lock test


def _set_embeddings(st, url):
    with st.db.session(write=True) as s:
        st.settings.set(s, "test", "embeddings.url", url)
        st.settings.set(s, "test", "embeddings.model", "fake-embed-1")
        st.settings.set(s, "test", "embeddings.min_score", 0.3)
    st.health_cache.clear()


def test_nothing_waits_on_the_network_while_holding_the_write_lock(wi, embed_url):
    """The research run with every external service slow (router /v1/models + /props, model replies, the workhost's
    capacity, workspace, file, session, exec, search and fetch routes, the embedding service): the probe writer never
    waits anywhere near that long."""
    _set_embeddings(wi.st, embed_url)
    fake_embed.STATE.update(down=False, calls=0, delay=SLOW)
    p, prj, c = research_setup(wi, name="Slow world")
    wi.post(f"/projects/{prj['id']}/knowledge", {"title": "Prior notes", "text": "Heat pump market notes from 2025."})
    fr.CFG["models_delay"] = SLOW
    wi.script.delay = 0.5
    wi.fake.delay.update({k: SLOW for k in ("capacity", "workspace", "file", "session", "exec", "search", "fetch")})
    modelcaps._cache(wi.st).clear()
    try:
        with GateProbe(wi.st) as probe:
            rid = wi.send(c["id"], "[[research]] heat pump market 2026 with sources")["run_id"]
            run = wi.wait_run(rid, timeout=300)
            # the person's own workspace and terminal under the same slow host
            wi.api.put(f"{BASE}/projects/{prj['id']}/workspace/file", params={"path": "x.txt"}, content=b"x")
            wi.get(f"/projects/{prj['id']}/workspace/tree")
            wi.post(f"/projects/{prj['id']}/workspace/exec", {"command": "echo hi"})
            wi.get("/status")
        assert run["status"] == "succeeded", run
        assert fake_embed.STATE["calls"] > 0, "the embedding service was never used: the test covers less than it claims"
        assert len(probe.waits) > 50
        assert probe.worst < SLOW * 0.66, f"a writer waited {probe.worst:.2f} s for the write lock (external calls take {SLOW} s)"
    finally:
        fake_embed.STATE["delay"] = 0.0
        fr.CFG["models_delay"] = 0.0


def test_the_write_lock_probe_catches_a_network_call_inside_a_write_transaction(wi, monkeypatch):
    """Control for the test above: with the residency guard switched off, choosing a model inside a write transaction calls
    the (slow) router, and the probe sees the stall."""
    fr.CFG["models_delay"] = SLOW
    monkeypatch.setattr(journal, "in_write_tx", lambda s: False)
    modelcaps._cache(wi.st).clear()
    mc = deps2.modelcaps(wi.st)
    from semechka import services
    from semechka.models import User
    try:
        with GateProbe(wi.st) as probe:
            time.sleep(0.2)
            with wi.st.db.session(write=True) as s:
                user = s.execute(select(User).where(User.email == EMAIL)).scalar_one()
                mc.list_models(wi.st, s, services.load_principal(s, user))
            time.sleep(0.2)
        assert probe.worst >= SLOW, f"the probe did not see a {SLOW} s stall (worst {probe.worst:.2f} s)"
    finally:
        fr.CFG["models_delay"] = 0.0


ROOT = Path(__file__).resolve().parents[1] / "semechka"


def _work_sources() -> list[Path]:
    return sorted([*(ROOT / "work").rglob("*.py"), ROOT / "routers" / "work_v2.py", ROOT / "routers" / "work_v2_profiles.py"])


def _is_write_with(node: ast.With) -> bool:
    for item in node.items:
        src = ast.unparse(item.context_expr)
        if "writer()" in src or ("session(" in src and "write=True" in src):
            return True
    return False


def test_no_work_coroutine_awaits_inside_a_write_transaction():
    """Static half of the rule: in Work code, no coroutine awaits while a `with ...session(write=True)` / `writer()` block is
    open, and no route awaits anything after `await abegin_write(ctx)` (the write lock is held from there to the commit)."""
    bad = []
    for path in _work_sources():
        tree = ast.parse(path.read_text())
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.AsyncFunctionDef):
                continue
            for node in ast.walk(fn):
                if isinstance(node, (ast.With, ast.AsyncWith)) and _is_write_with(node):
                    for inner in ast.walk(node):
                        if isinstance(inner, ast.Await):
                            bad.append(f"{path.name}:{inner.lineno} awaits inside a write transaction ({fn.name})")
            held = False
            for stmt in fn.body:
                for inner in ast.walk(stmt):
                    if isinstance(inner, ast.Await):
                        src = ast.unparse(inner.value)
                        if "abegin_write(" in src:
                            held = True
                        elif held:
                            bad.append(f"{path.name}:{inner.lineno} awaits after abegin_write ({fn.name}): {src[:80]}")
    assert not bad, "\n".join(bad)
