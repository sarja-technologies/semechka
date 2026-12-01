"""Tests for Semechka Work 0.23.0 backend overhaul:
- ThinkSplitter & strip_thinking privacy (never leaks <think> or reasoning_enc)
- Pseudo-tool-call rescue in native tool mode
- Tri-mode cancellation (normal, graceful with summary, hard immediate session close)
- Immediate post-cancel message submission starting a fresh run
- Workspace provenance (source vs generated), search, and directory ZIP download
- Native DOCX/XLSX/PPTX deliverable generation and sandboxed HTML previews
"""
from __future__ import annotations

import asyncio
import io
import zipfile

from sqlalchemy import select

from semechka import docgen_svc
from semechka.work import proto, runs, storage
from semechka.work.models import WkAgent, WkRun, WkStep, WorkMessage

from .test_work2_profiles import enable_work, mkprofile, w  # noqa: F401
from .work2_fakes import Reply, call, say, w2, wait_until  # noqa: F401

BASE = "/api/work/v2"


def test_think_splitter_separates_inline_thoughts_across_chunk_boundaries():
    sp = proto.ThinkSplitter()
    out_v, out_r = [], []
    chunks = ["Hello ", "<thi", "nk>internal ", "step 1</th", "ink>world! ", "<thinking>secret"]
    for ch in chunks:
        v, r = sp.feed(ch)
        out_v.append(v)
        out_r.append(r)
    v, r = sp.finish()
    out_v.append(v)
    out_r.append(r)
    assert "".join(out_v) == "Hello world! "
    assert "".join(out_r) == "internal step 1secret"
    assert proto.strip_thinking("<think>secret plan</think>Clean answer") == "Clean answer"
    assert proto.strip_thinking("orphan reasoning</think>Actual reply<think>cut off") == "Actual reply"


def test_rescue_tool_calls_extracts_tag_and_fenced_json_without_leaking_json():
    idx = proto.tool_index([proto.FILE_TOOL])
    calls_out, clean = proto.rescue_tool_calls(
        'Checking file size now.\n<tool_call>{"name": "get_file_size", "arguments": {"path": "/work/a.py"}}</tool_call>',
        idx,
    )
    assert len(calls_out) == 1 and calls_out[0]["name"] == "get_file_size"
    assert clean == "Checking file size now."

    calls2, clean2 = proto.rescue_tool_calls(
        '```json\n{"tool": "get_file_size", "args": {"path": "/work/b.py"}}\n```',
        idx,
    )
    assert len(calls2) == 1 and calls2[0]["name"] == "get_file_size"
    assert clean2 == ""


def test_said_never_falls_back_to_private_reasoning_enc(w2):
    cid = w2.conversation(mode="full")
    w2.model.script("priv", lambda t, m, tools: say("Done."))
    rid = w2.send(cid, "[[priv]] Quick check")["run_id"]
    w2.wait_run(rid)
    with w2.st.db.session(write=True) as s:
        run = s.get(WkRun, rid)
        lead = runs.lead_of(s, run.id)
        s.add(WkStep(agent_id=lead.id, n=99, kind="assistant",
                     content_enc=runs.enc(w2.st, run.org_id, "<think>TOP_SECRET_CHAIN</think>"),
                     reasoning_enc=runs.enc(w2.st, run.org_id, "PRIVATE_REASONING_NEVER_LEAK")))
        s.flush()
        said = runs._said(w2.st, s, run, lead.id)
        assert "PRIVATE_REASONING_NEVER_LEAK" not in said
        assert "TOP_SECRET_CHAIN" not in said


def test_immediate_message_after_stop_starts_new_run_not_dropped_inbox(w2):
    cid = w2.conversation(mode="full")
    w2.model.script("slow1", lambda t, m, tools: Reply(text="Slow work", delay=4.0))
    w2.model.script("fast2", lambda t, m, tools: say("Immediate second reply."))
    r1 = w2.send(cid, "[[slow1]] first")["run_id"]
    wait_until(lambda: any(a.status == "running" for a in w2.agents(r1)), what="lead running")
    rc = w2.api.post(f"{BASE}/runs/{r1}/cancel", json={"mode": "normal"})
    assert rc.status_code == 200
    sent2 = w2.send(cid, "[[fast2]] Immediate follow-up question")
    assert sent2["delivered"] == "new_run"
    assert sent2["run_id"] != r1
    w2.wait_run(sent2["run_id"])
    w2.wait_run(r1)
    assert w2.run(sent2["run_id"])["status"] == "succeeded"
    assert w2.run(r1)["status"] == "cancelled"
    assert any("Immediate second reply." in txt for _r, txt in w2.messages(cid))


def test_graceful_stop_checkpoints_and_writes_summary_message(w2):
    cid = w2.conversation(mode="full")

    def scripted(turn, m, tools):
        if turn == 0:
            return call("write_file", path="notes.md", content="saved")
        if any("graceful stop" in (x.get("content") or "").lower() for x in m):
            return say("Completed: wrote notes.md. Unfinished: remaining analysis.")
        return Reply(text="Still working...", delay=4.0)

    w2.model.script("gstop", scripted)
    rid = w2.send(cid, "[[gstop]] start work")["run_id"]
    wait_until(lambda: len(w2.model.calls_for("gstop")) >= 2, what="second turn started")
    rc = w2.api.post(f"{BASE}/runs/{rid}/cancel", json={"mode": "graceful"})
    assert rc.status_code == 200
    assert rc.json()["cancel_mode"] == "graceful"
    fin = w2.wait_run(rid)
    assert fin["status"] == "cancelled"
    msgs = w2.messages(cid)
    assert any(role == "assistant" and "notes.md" in body for role, body in msgs)


def test_hard_stop_terminates_immediately_and_preserves_workspace_files(w2):
    cid = w2.conversation(mode="full")
    up = w2.api.put(f"{BASE}/conversations/{cid}/workspace/file?path=uploads/keep.txt", content=b"important-data")
    assert up.status_code == 200 and up.json() == {"path": "uploads/keep.txt", "size": 14}
    tr = w2.api.get(f"{BASE}/conversations/{cid}/workspace/tree?depth=2").json()
    assert any(e["path"] == "uploads/keep.txt" and e.get("origin") == "source" for e in tr["entries"])
    w2.model.script("hstop", lambda t, m, tools: Reply(text="Long inference", delay=15.0))
    rid = w2.send(cid, "[[hstop]] work")["run_id"]
    wait_until(lambda: any(a.status == "running" for a in w2.agents(rid)), what="lead running")
    rc = w2.api.post(f"{BASE}/runs/{rid}/cancel", json={"mode": "hard"})
    assert rc.status_code == 200 and rc.json()["cancel_mode"] == "hard"
    fin = w2.wait_run(rid, timeout=5.0)
    assert fin["status"] == "cancelled"
    assert all(a.status == "cancelled" for a in w2.agents(rid))
    dl = w2.api.get(f"{BASE}/conversations/{cid}/workspace/file?path=uploads/keep.txt")
    assert dl.status_code == 200 and dl.content == b"important-data"


def test_workspace_provenance_search_and_zip_download(w2):
    cid = w2.conversation(mode="full")
    w2.api.put(f"{BASE}/conversations/{cid}/workspace/file?path=src/input.csv", content=b"a,b\n1,2\n")
    w2.model.script("genf", lambda t, m, tools: call("write_file", path="out/report.md", content="# Generated\n") if t == 0 else say("Wrote report."))
    rid = w2.send(cid, "[[genf]] generate report")["run_id"]
    w2.wait_run(rid)

    tree = w2.api.get(f"{BASE}/conversations/{cid}/workspace/tree?depth=3").json()
    by_path = {e["path"]: e for e in tree["entries"]}
    assert by_path["src/input.csv"]["origin"] == "source"
    assert by_path["out/report.md"]["origin"] == "generated"

    srch = w2.api.get(f"{BASE}/conversations/{cid}/workspace/search?q=report").json()
    assert [e["path"] for e in srch["entries"]] == ["out/report.md"]

    zres = w2.api.get(f"{BASE}/conversations/{cid}/workspace/zip?path=")
    assert zres.status_code == 200 and zres.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(zres.content)) as zf:
        assert set(zf.namelist()) >= {"src/input.csv", "out/report.md"}
        assert zf.read("src/input.csv") == b"a,b\n1,2\n"
        assert zf.read("out/report.md") == b"# Generated\n"


def test_office_deliverables_and_html_previews(w2):
    cid = w2.conversation(mode="full")

    docx_b = docgen_svc.make_docx("Quarterly Brief", [{"type": "heading", "text": "Summary", "level": 1},
                                                      {"type": "paragraph", "text": "Revenue grew 18%."}])
    xlsx_b = docgen_svc.make_xlsx({"Metrics": [["Quarter", "ARR"], ["Q4", 420000]]})
    pptx_b = docgen_svc.make_pptx("Board Deck", [{"title": "Highlights", "bullets": ["Zero downtime", "Fast Work UX"]}])

    with w2.st.db.session(write=True) as s:
        from semechka.work import profiles as P
        c = runs.conversation_for(s, w2.user_id, cid)
        a_doc = P.save_artifact(w2.st, s, org_id=c.org_id, owner_user_id=w2.user_id, profile_id=c.profile_id,
                                project_id=None, run_id=None, conversation_id=cid, title="Quarterly Brief", kind="document",
                                mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document", data=docx_b).id
        a_xls = P.save_artifact(w2.st, s, org_id=c.org_id, owner_user_id=w2.user_id, profile_id=c.profile_id,
                                project_id=None, run_id=None, conversation_id=cid, title="Metrics", kind="data",
                                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", data=xlsx_b).id
        a_ppt = P.save_artifact(w2.st, s, org_id=c.org_id, owner_user_id=w2.user_id, profile_id=c.profile_id,
                                project_id=None, run_id=None, conversation_id=cid, title="Board Deck", kind="document",
                                mime="application/vnd.openxmlformats-officedocument.presentationml.presentation", data=pptx_b).id

    r_doc = w2.api.get(f"{BASE}/artifacts/{a_doc}/preview")
    assert r_doc.status_code == 200 and "Revenue grew 18%." in r_doc.text
    r_xls = w2.api.get(f"{BASE}/artifacts/{a_xls}/preview")
    assert r_xls.status_code == 200 and "420000" in r_xls.text
    r_ppt = w2.api.get(f"{BASE}/artifacts/{a_ppt}/preview")
    assert r_ppt.status_code == 200 and "Fast Work UX" in r_ppt.text
