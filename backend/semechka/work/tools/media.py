"""The orchestrator's model tools (Semechka Work 0.22.1).

The person picks ONE model, the orchestrator. It decides everything else itself:

  * list_models      the language models it can give its helpers (spawn_agent model=<id>; the Spark's router loads a model on
                     its first request) and the image and video models of this server, with what is loaded right now;
  * generate_image   a picture through Semechka's own image pipeline (the media engine loads the image model on demand);
  * generate_video   a video through the video pipeline (same).

A generated picture or video is queued like any job the person starts from Images or Videos (same access, quota, retention and
storage rules: it runs as the person who started the run), waited for, and published as a Work artifact of this run.
No write transaction is held while waiting: the job is queued in one short transaction, then polled with reads.
"""
from __future__ import annotations

import asyncio
import time

from sqlalchemy import select

from ..contracts import ArtifactRef, ToolCtx, ToolResult, ToolSpec
from ..journal import in_db, read, write
from .core import ToolError, _fenced, _obj, S, I

POLL_S = 4.0
IMAGE_WAIT_S = 20 * 60
VIDEO_WAIT_S = 60 * 60


def _principal(s, user_id: str):
    from .. import runs
    u, p = runs.principal_of(s, user_id)
    if u is None:
        raise ToolError("The person who started this run no longer exists.")
    return u, p


def _media_models(st, s, p, kind: str) -> list[dict]:
    from ... import media_svc, services
    out = []
    try:
        if media_svc.unavailable_reason(s, kind):
            return []
    except Exception:  # noqa: BLE001 - an older media service: list what access allows
        pass
    for m, b in services.accessible_models(s, p, st, kind, include_hidden=False):
        info = media_svc.media_info(m) or {}
        out.append({"id": m.id, "name": m.alias, "kind": kind, "modes": info.get("modes") or [],
                    "profile": bool(media_svc.profile_info(m))})
    return [x for x in out if not x["profile"]]


async def _list_models(ctx: ToolCtx, args: dict) -> ToolResult:
    from .. import deps2, engine
    await engine.warm_models(ctx.st)
    mc = deps2.modelcaps(ctx.st)

    def q(s):
        _u, p = _principal(s, ctx.user_id)
        llms = mc.models_payload(mc.list_models(ctx.st, s, p))
        return llms, _media_models(ctx.st, s, p, "image"), _media_models(ctx.st, s, p, "video")
    llms, images, videos = await in_db(read, ctx.st, q)
    lines = ["Language models for helpers (spawn_agent model=<id>; an unloaded one loads on its first request, which takes "
             "a minute or two and uses the memory shown):"]
    for m in llms:
        if not m.get("work_ready") or (m.get("context_profile") and m.get("state") != "loaded"):
            continue      # a context variant is the same model loaded a second time: offered only when already loaded
        bits = [m.get("family") or "", f"{round((m.get('context') or 0) / 1024)}k context" if m.get("context") else "",
                f"{m.get('memory_gib')} GiB" if m.get("memory_gib") else "", m.get("state") or ""]
        lines.append(f"- {m['id']}: {m.get('label')} ({', '.join(b for b in bits if b)})")
    if len(lines) == 1:
        lines.append("- none ready for Work")
    lines.append("Image models (generate_image model=<id>):" if images else "No image model is available to this person.")
    lines += [f"- {m['id']}: {m['name']}" for m in images]
    lines.append("Video models (generate_video model=<id>):" if videos else "No video model is available to this person.")
    lines += [f"- {m['id']}: {m['name']}" for m in videos]
    lines.append("Prefer models that are already loaded; load another only when the task needs it (it shares the machine's "
                 "memory with everyone else).")
    return ToolResult(content="\n".join(lines), summary=f"{sum(1 for m in llms if m.get('work_ready'))} language, "
                      f"{len(images)} image and {len(videos)} video models",
                      data={"llm": [m["id"] for m in llms if m.get("work_ready")], "image": [m["id"] for m in images],
                            "video": [m["id"] for m in videos]})


def _queue(ctx: ToolCtx, kind: str, args: dict) -> str:
    """Queue one image or video job as the person (the same route the Images and Videos screens use) and return its id."""
    from fastapi import HTTPException

    from ...deps import Ctx
    from ...routers import media as R
    from ...routers.media_image import ImageJobIn, create_image_job

    prompt = " ".join(str(args.get("prompt") or "").split())
    if not prompt:
        raise ToolError("prompt must describe the picture or video.")

    def tx(s):
        u, p = _principal(s, ctx.user_id)
        models = _media_models(ctx.st, s, p, kind)
        want = str(args.get("model") or "").strip()
        pick = next((m for m in models if want and (m["id"] == want or m["name"].lower() == want.lower())), None)
        if pick is None:
            if want:
                raise ToolError(f"There is no {kind} model '{want}' for this person. Call list_models.")
            if not models:
                raise ToolError(f"No {kind} model is available to this person on this server.")
            pick = models[0]
        c = Ctx(user=u, principal=p, session=None, s=s, st=ctx.st, ip="work", client_name="Semechka Work")
        key = f"work2:{ctx.idempotency_key}"[:128]
        common = {"model_id": pick["id"], "prompt": prompt[:4000], "enqueue": True, "idempotency_key": key, "save": True,
                  "origin": "studio" if kind == "image" else None}
        if args.get("negative_prompt"):
            common["negative_prompt"] = str(args["negative_prompt"])[:2000]
        try:
            if kind == "image":
                for k in ("width", "height"):
                    if isinstance(args.get(k), int):
                        common[k] = int(args[k])
                body = ImageJobIn(**{k: v for k, v in common.items() if v is not None})
                out = asyncio.run(create_image_job(body, c))
            else:
                v = {k: v for k, v in common.items() if v is not None and k != "origin"}
                if args.get("aspect") in ("16:9", "9:16", "4:3", "1:1"):
                    v["aspect"] = args["aspect"]
                if isinstance(args.get("seconds"), (int, float)) and args["seconds"] > 0:
                    v["seconds"] = float(args["seconds"])
                fields = R.JobIn.model_fields
                body = R.JobIn(kind="video", **{k: x for k, x in v.items() if k in fields})
                out = asyncio.run(R.create_job(body, c))
        except HTTPException as e:
            d = e.detail if isinstance(e.detail, dict) else {"message": str(e.detail)}
            raise ToolError(f"The {kind} could not be started: {d.get('message') or d}") from None
        s.commit()
        return out["id"], pick["name"]
    return tx


async def _generate(ctx: ToolCtx, args: dict, kind: str) -> ToolResult:
    from ... import media_svc
    from ...media_models import MediaAsset, MediaJob
    from .. import deps2

    jid, model_name = await in_db(write, ctx.st, _queue(ctx, kind, args))
    ctx.emit("delta", {"kind": "stdout", "text": f"{kind.capitalize()} queued with {model_name} ({jid}).\n"})
    deadline = time.monotonic() + (IMAGE_WAIT_S if kind == "image" else VIDEO_WAIT_S)
    last = ""
    try:
        while True:
            def q(s):
                j = s.get(MediaJob, jid)
                return (j.status, j.progress_text or "", j.error or "") if j is not None else ("missing", "", "")
            status, text, err = await in_db(read, ctx.st, q)
            if status == "completed":
                break
            if status in ("failed", "cancelled", "missing"):
                raise ToolError(f"The {kind} job {jid} {status}" + (f": {err}" if err else "."))
            if text and text != last:
                ctx.emit("delta", {"kind": "stdout", "text": f"{kind.capitalize()}: {text}\n"})
                last = text
            if ctx.cancel.is_set():
                await media_svc.cancel(ctx.st, jid)
                raise ToolError(f"Cancelled; the {kind} job {jid} was cancelled too.")
            if time.monotonic() > deadline:
                raise ToolError(f"The {kind} job {jid} is still running after the time limit; it continues in the person's "
                                f"{'Images' if kind == 'image' else 'Videos'} list.")
            try:
                await asyncio.wait_for(ctx.cancel.wait(), timeout=POLL_S)
            except asyncio.TimeoutError:
                pass
    except asyncio.CancelledError:
        try:
            await media_svc.cancel(ctx.st, jid)
        except Exception:
            pass
        raise

    def assets(s):
        rows = list(s.execute(select(MediaAsset).where(MediaAsset.job_id == jid, MediaAsset.kind == kind)
                              .order_by(MediaAsset.created_at)).scalars())
        return [(a.id, a.mime, media_svc.read_asset(ctx.st, a)) for a in rows]
    files = await in_db(read, ctx.st, assets)
    if not files:
        raise ToolError(f"The {kind} job {jid} finished without a file.")
    prof_mod = deps2.profiles(ctx.st)
    title = str(args.get("title") or args.get("prompt") or kind)[:120]
    refs: list[ArtifactRef] = []

    def tx(s, run, a):
        out = []
        art_kind = "image" if kind == "image" else "video"
        for n, (aid, mime, data) in enumerate(files):
            row = prof_mod.save_artifact(ctx.st, s, org_id=run.org_id, owner_user_id=run.user_id, profile_id=run.profile_id,
                                         project_id=run.project_id, run_id=run.id, conversation_id=run.conversation_id,
                                         title=title if len(files) == 1 else f"{title} ({n + 1})", kind=art_kind,
                                         mime=mime, data=data, agent_id=ctx.agent_id, tool_call_id=ctx.tool_call_id)
            if row.kind != art_kind:
                row.kind = art_kind
                s.flush()
            out.append((row.id, row.title, row.kind))
        return out
    for aid, t, k in await _fenced(ctx, tx):
        refs.append(ArtifactRef(artifact_id=aid, title=t, kind=k))
    return ToolResult(content=f"Made {len(refs)} {kind}(s) with {model_name} and published them as artifacts "
                              f"({', '.join(r.artifact_id for r in refs)}). The person sees them in the Artifacts panel.",
                      summary=f"Made a {kind} with {model_name}", artifacts=refs,
                      data={"job_id": jid, "artifacts": [r.artifact_id for r in refs]})


async def _generate_image(ctx: ToolCtx, args: dict) -> ToolResult:
    return await _generate(ctx, args, "image")


async def _generate_video(ctx: ToolCtx, args: dict) -> ToolResult:
    return await _generate(ctx, args, "video")


def media_tools() -> list[ToolSpec]:
    return [
        ToolSpec("list_models", "List the models you can use: language models for helpers (give spawn_agent model=<id>), and "
                                "the image and video models for generate_image and generate_video, with what is loaded now.",
                 _obj({}), "read", _list_models, timeout_s=60),
        ToolSpec("generate_image", "Make a picture with one of this server's image models (list_models). The image model is "
                                   "loaded on demand. The picture is published as an artifact.",
                 _obj({"prompt": S, "model": S, "title": S, "negative_prompt": S, "width": I, "height": I}, ["prompt"]),
                 "read", _generate_image, replay="never", timeout_s=IMAGE_WAIT_S + 120),
        ToolSpec("generate_video", "Make a short video with one of this server's video models (list_models). The video model "
                                   "is loaded on demand; a video takes minutes. It is published as an artifact.",
                 _obj({"prompt": S, "model": S, "title": S, "negative_prompt": S, "seconds": I,
                       "aspect": {"type": "string", "enum": ["16:9", "9:16", "4:3", "1:1"]}}, ["prompt"]),
                 "read", _generate_video, replay="never", timeout_s=VIDEO_WAIT_S + 120),
    ]
