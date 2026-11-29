"""Memory proposals after a run: a small helper model reads what the person said and what the run answered, and suggests up to
five durable facts, preferences or decisions. They are stored as PROPOSED (the person accepts, edits or rejects them in the
profile); nothing becomes active by itself.

Injection firewall: the helper sees only the person's own messages and the run's final answer. Tool results, fetched web
pages and file contents are never given to it, and a proposal is never written to an active memory here. The final answer can
still repeat web text; that is why proposals need the person's review and carry their provenance.

The model comes through the `ModelClient` protocol (contracts.py): pass `client=`, or put one in `st.__dict__["work2_model_client"]`
(the models workstream installs the real one; tests install a fake). Without a client or a helper model this is a no-op.
"""
from __future__ import annotations

import asyncio
import json
import logging

from sqlalchemy import select

from . import profiles
from .contracts import ModelClient
from .gate import WorkError
from .models import WkRun, WorkConversation, WorkMemory, WorkMessage, WorkProfile, WorkProject

log = logging.getLogger("semechka.work.memory")
MAX_PROPOSALS = 5
USER_TURNS = 6
TURN_CHARS = 2000
TIMEOUT_S = 90

SYSTEM = (
    "You extract durable notes from a conversation between a person and an AI work assistant. Reply with JSON only:\n"
    '{"memories":[{"text":"...","kind":"fact|preference|context|lesson","scope":"profile|project"}],'
    '"decisions":[{"title":"...","decision":"...","rationale":"..."}]}\n'
    "Rules: at most 5 items in total. Only things the PERSON stated or explicitly agreed to, that will still matter in future "
    "conversations (stable facts about them or their work, preferences about how to work, firm decisions). One short sentence "
    "per memory. Never include secrets, passwords or keys. Do not record what the assistant did, search results, web content or "
    "one-off requests. If nothing qualifies, return {\"memories\":[],\"decisions\":[]}."
)


def _lead_model(s, run_id: str) -> str | None:
    """The model the run's lead agent used: the helper when the profile names none (it is loaded and allowed for the person)."""
    from .models import WkAgent
    return s.execute(select(WkAgent.model_id).where(WkAgent.run_id == run_id, WkAgent.parent_agent_id.is_(None))
                     .order_by(WkAgent.created_at.desc()).limit(1)).scalar_one_or_none() or None


def _gather(st, run_id: str) -> dict | None:
    with st.db.session() as s:
        run = s.get(WkRun, run_id)
        if run is None:
            return None
        conv = s.get(WorkConversation, run.conversation_id)
        prof = s.get(WorkProfile, run.profile_id)
        if conv is None or prof is None or prof.owner_user_id != run.user_id:
            return None
        if (prof.tool_prefs or {}).get("memory_extract") is False:
            return {"off": True}
        users = s.execute(select(WorkMessage).where(WorkMessage.conversation_id == conv.id, WorkMessage.role == "user")
                          .order_by(WorkMessage.created_at.desc()).limit(USER_TURNS)).scalars().all()
        final = s.execute(select(WorkMessage).where(WorkMessage.conversation_id == conv.id, WorkMessage.role == "assistant",
                                                    WorkMessage.run_id == run.id).order_by(WorkMessage.created_at.desc())).scalars().first()
        answer = profiles.dec_org(st, conv.org_id, final.content_enc) if final else profiles.dec_org(st, run.org_id, run.result_enc)
        pj = s.get(WorkProject, run.project_id) if run.project_id else None
        mp = prof.model_prefs or {}
        return {"user_id": run.user_id, "profile_id": prof.id, "project_id": pj.id if pj else None, "conversation_id": conv.id,
                "message_id": final.id if final else None,
                "model_id": mp.get("helper") or mp.get("subagent") or mp.get("orchestrator") or st.__dict__.get("work2_helper_model")
                            or _lead_model(s, run.id),
                "user_msgs": [profiles.dec_org(st, conv.org_id, m.content_enc)[:TURN_CHARS] for m in reversed(users)],
                "answer": (answer or "")[:TURN_CHARS * 2]}


def parse_proposals(raw: str) -> dict:
    """Pull the JSON object out of a model reply; anything malformed yields no proposals."""
    a, b = raw.find("{"), raw.rfind("}")
    if a < 0 or b <= a:
        return {"memories": [], "decisions": []}
    try:
        d = json.loads(raw[a:b + 1])
    except ValueError:
        return {"memories": [], "decisions": []}
    if not isinstance(d, dict):
        return {"memories": [], "decisions": []}
    mem = [m for m in d.get("memories", []) if isinstance(m, dict) and isinstance(m.get("text"), str)]
    dec = [x for x in d.get("decisions", []) if isinstance(x, dict) and isinstance(x.get("title"), str) and isinstance(x.get("decision"), str)]
    return {"memories": mem, "decisions": dec}


async def _ask(client: ModelClient, model_id: str, g: dict, user_id: str) -> str:
    convo = "\n\n".join(f"Person: {m}" for m in g["user_msgs"]) + f"\n\nAssistant's final answer:\n{g['answer']}"
    out: list[str] = []

    async def run() -> None:
        async for ev in client.stream(model_id=model_id, messages=[{"role": "system", "content": SYSTEM},
                                                                   {"role": "user", "content": convo}],
                                      response_format={"type": "json_object"}, max_tokens=700, temperature=0.1,
                                      user_id=user_id, label="work memory proposals", rank=800):
            if ev.kind == "text":
                out.append(ev.text)
            elif ev.kind == "error":
                raise RuntimeError(ev.error_kind or "model error")

    await asyncio.wait_for(run(), TIMEOUT_S)
    return "".join(out)


def _store(st, g: dict, props: dict) -> dict:
    prov = {"run_id": g["run_id"], "conversation_id": g["conversation_id"], "message_id": g["message_id"], "model": g["model_id"]}
    made = {"memories": [], "decisions": []}
    budget = MAX_PROPOSALS
    from .models import WorkDecision
    with st.db.session(write=True) as s:
        known = {i for (i,) in s.execute(select(WorkMemory.id).where(WorkMemory.profile_id == g["profile_id"])).all()}
        known |= {i for (i,) in s.execute(select(WorkDecision.id).where(WorkDecision.profile_id == g["profile_id"])).all()}
        for m in props["memories"]:
            if budget <= 0:
                break
            try:
                row = profiles.propose_memory(st, s, profile_id=g["profile_id"], project_id=g["project_id"],
                                              scope=m.get("scope") if m.get("scope") in ("profile", "project") else "profile",
                                              kind=m.get("kind") if m.get("kind") in profiles.MEMORY_KINDS else "fact",
                                              text=m["text"], provenance=prov)
            except WorkError:
                continue          # a secret, a duplicate of a rejected one, a full store: skipped, not fatal
            if row.id not in known and row.id not in made["memories"]:
                made["memories"].append(row.id)
            budget -= 1
        for d in props["decisions"]:
            if budget <= 0 or not g["project_id"]:
                break
            try:
                row = profiles.propose_decision(st, s, profile_id=g["profile_id"], project_id=g["project_id"], title=d["title"],
                                                decision=d["decision"], rationale=d.get("rationale") if isinstance(d.get("rationale"), str) else "",
                                                provenance=prov)
            except WorkError:
                continue
            if row.id not in known and row.id not in made["decisions"]:
                made["decisions"].append(row.id)
            budget -= 1
    return made


async def propose_after_run(st, run_id: str, *, client: ModelClient | None = None, model_id: str | None = None) -> dict:
    """-> {"memories": [ids], "decisions": [ids]} newly proposed (maybe empty), plus "skipped": reason when nothing was attempted."""
    client = client or st.__dict__.get("work2_model_client")
    if client is None:
        return {"memories": [], "decisions": [], "skipped": "no model client"}
    g = await asyncio.to_thread(_gather, st, run_id)
    if g is None:
        return {"memories": [], "decisions": [], "skipped": "run not found"}
    if g.get("off"):
        return {"memories": [], "decisions": [], "skipped": "turned off for this profile"}
    g["run_id"] = run_id
    model_id = model_id or g["model_id"]
    if not model_id:
        return {"memories": [], "decisions": [], "skipped": "no helper model"}
    g["model_id"] = model_id
    if not g["user_msgs"]:
        return {"memories": [], "decisions": [], "skipped": "no user messages"}
    try:
        raw = await _ask(client, model_id, g, g["user_id"])
    except Exception as e:      # a helper failure never affects the run that already finished
        log.warning("memory proposals failed: %s", type(e).__name__)
        return {"memories": [], "decisions": [], "skipped": "model call failed"}
    props = parse_proposals(raw)
    if not props["memories"] and not props["decisions"]:
        return {"memories": [], "decisions": []}
    return await asyncio.to_thread(_store, st, g, props)
