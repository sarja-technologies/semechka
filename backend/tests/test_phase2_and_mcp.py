"""Comprehensive automated integration tests for Semechka Phase 2 (Long-Form Film Generation)
and the Official Semechka MCP Server (all 20 mandatory test areas)."""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select

# Make the standalone mcp/ package importable in backend test runs
MCP_ROOT = Path(__file__).resolve().parents[2] / "mcp"
if str(MCP_ROOT) not in sys.path:
    sys.path.insert(0, str(MCP_ROOT))

from semechka import film_engine, film_planner, media_queue, tokens_svc
from semechka.media_models import MediaJob
from semechka.models import Backend, Model, User
from semechka.models_film import FilmNode, FilmProduction

from semechka_mcp.client import SemechkaClient, current_bearer_token, current_transport_mode
from semechka_mcp.http_app import create_http_app
from semechka_mcp.server import build_mcp_server

from .imajutsu_helpers import boot_images


class _ASGISemechkaClient(SemechkaClient):
    """SemechkaClient bound directly to an in-process FastAPI ASGI app for fast, real HTTP-level integration testing."""

    def __init__(self, asgi_app, token: str = ""):
        super().__init__(base_url="http://testserver", token=token)
        self._asgi_app = asgi_app

    def _client(self, timeout: float | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self._asgi_app),
            base_url=self.base_url,
            timeout=timeout or self.timeout,
            headers={"Authorization": f"Bearer {self._effective_token()}", "User-Agent": "semechka-mcp-test/0.20.0"},
        )


def _setup_h3_env(app, st, sarness_url):
    a = boot_images(app, st, sarness_url)
    with st.db.session(write=True) as s:
        st.settings.set(s, "test", "media.video_max_seconds", 15)
        st.settings.set(s, "test", "media.max_queued_jobs", 25)
        st.settings.set(s, "test", "ui.video_gen", True)
        media_b = s.execute(select(Backend).where(Backend.enabled == True)).scalars().first()
        user = s.execute(select(User).order_by(User.created_at.asc())).scalars().first()
        assert media_b and user
        vid_m = Model(
            backend_id=media_b.id,
            real_id="video:minimax-h3",
            alias="minimax-h3",
            enabled=True,
            available=True,
            capabilities=["video"],
            meta={
                "vram_estimate_mb": 51006,
                "media": {
                    "kind": "video",
                    "modes": ["t2v", "i2v", "flf", "r2v"],
                    "mode_pictures": {"t2v": 0, "i2v": 1, "flf": 2, "r2v": 9},
                    "audio": True,
                    "speed_switch": True,
                    "fast_steps": 8,
                    "defaults": {"width": 864, "height": 480, "frames": 124, "fps": 24, "steps": 8},
                    "limits": {
                        "resolutions": [[672, 384], [864, 480], [1056, 608], [1376, 768], [480, 864], [768, 1376], [768, 768]],
                        "frames": [56, 362],
                        "frame_step": 1,
                        "durations": [4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0, 13.0, 14.0, 15.0],
                        "fps": [24, 24],
                        "duration_alignment": "h3_17k_plus_5",
                        "output_fps_options": [24, 30, 48, 60],
                        "attachment_roles": ["first_frame", "last_frame", "subject", "style", "motion", "audio"],
                        "attachment_limits": {"first_frame": 1, "last_frame": 1, "ref_images": 9, "ref_videos": 3, "ref_audios": 3},
                        "steps": [9, 50],
                    },
                    "timing": {"t2v": {"typical_seconds": 51.0}},
                },
            },
        )
        s.add(vid_m)
        s.flush()
        tok_hermes, sec_hermes = tokens_svc.create_token(
            s, user_id=user.id, name="Hermes Autonomous", client_name="Hermes Agent",
            scopes=list(tokens_svc.AGENT_AUTONOMOUS_SCOPES), quota_max_active=2, quota_max_queued=15,
        )
        tok_claude, sec_claude = tokens_svc.create_token(
            s, user_id=user.id, name="Claude Isolated", client_name="Claude Code",
            scopes=list(tokens_svc.AGENT_AUTONOMOUS_SCOPES), quota_max_active=2, quota_max_queued=15, isolate_jobs=True,
        )
        tok_ro, sec_ro = tokens_svc.create_token(
            s, user_id=user.id, name="Read Only", client_name="Auditor",
            scopes=list(tokens_svc.READONLY_SCOPES),
        )
        tok_quota, sec_quota = tokens_svc.create_token(
            s, user_id=user.id, name="Tiny Quota", client_name="TightBot",
            scopes=list(tokens_svc.AGENT_AUTONOMOUS_SCOPES), quota_max_queued=2, isolate_jobs=True,
        )
        return a, user.id, vid_m.id, {
            "hermes": (tok_hermes.id, sec_hermes),
            "claude": (tok_claude.id, sec_claude),
            "ro": (tok_ro.id, sec_ro),
            "quota": (tok_quota.id, sec_quota),
        }


async def _call_tool(mcp, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    res = await mcp.call_tool(name, args or {})
    # FastMCP call_tool returns (content_list, structured_dict) or list[TextContent]
    if isinstance(res, tuple) and len(res) == 2 and isinstance(res[1], dict):
        return res[1]
    items = res[0] if isinstance(res, tuple) else res
    if isinstance(items, list) and items:
        txt = getattr(items[0], "text", None)
        if txt:
            return json.loads(txt)
    if isinstance(res, dict):
        return res
    raise AssertionError(f"Unexpected MCP tool output for {name}: {res!r}")


@pytest.mark.asyncio
async def test_mcp_discovery_capabilities_models_and_validation(app, st, sarness_url, monkeypatch):
    """Covers Areas 1, 2, 3: MCP tool/resource discovery, argument validation, model & capability reporting."""
    monkeypatch.setenv("SEMECHKA_PLANNER_LLM_URL", "off")
    a, _uid, _vid_mid, toks = _setup_h3_env(app, st, sarness_url)
    with a.c:
        client = _ASGISemechkaClient(app, token=toks["hermes"][1])
        mcp = build_mcp_server(client)

        tools = await mcp.list_tools()
        names = {t.name for t in tools}
        expected = {
            "semechka_list_models", "semechka_generate_video", "semechka_generate_film", "semechka_plan_film",
            "semechka_queue_jobs", "semechka_list_jobs", "semechka_get_job", "semechka_get_queue",
            "semechka_cancel_job", "semechka_pause_job", "semechka_resume_job", "semechka_retry_job",
            "semechka_upload_reference", "semechka_list_assets", "semechka_get_asset",
            "semechka_get_film_timeline", "semechka_regenerate_shot", "semechka_get_capabilities",
        }
        assert expected.issubset(names), f"Missing MCP tools: {expected - names}"

        templates = await mcp.list_resource_templates()
        uris = {str(t.uriTemplate) for t in templates}
        assert "semechka://jobs/{job_id}" in uris
        assert "semechka://films/{film_id}/manifest" in uris
        assert "semechka://assets/{asset_id}" in uris

        caps = await _call_tool(mcp, "semechka_get_capabilities")
        assert caps["ok"] is True
        assert caps["client"]["client_name"] == "Hermes Agent"
        assert caps["single_clip"]["duration_range_s"] == [4, 15]
        assert caps["long_form_film"]["duration_range_s"] == [16, 180]

        models = await _call_tool(mcp, "semechka_list_models", {"kind": "video"})
        assert models["ok"] is True
        h3 = next(m for m in models["models"] if m["alias"] == "minimax-h3")
        assert h3["output_fps_options"] == [24, 30, 48, 60]
        assert "first_frame" in h3["attachment_roles"]

        # Validation: unknown model rejected cleanly
        bad = await _call_tool(mcp, "semechka_generate_video", {"prompt": "test", "model": "does-not-exist"})
        assert bad["ok"] is False
        assert bad["error"]["code"] == "unknown_model"


@pytest.mark.asyncio
async def test_mcp_reference_upload_ssrf_and_asset_retrieval(app, st, sarness_url, tmp_path, monkeypatch):
    """Covers Areas 4, 16: Reference upload (STDIO + base64), SSRF/local-path protection, signed download URL + local save."""
    monkeypatch.setenv("SEMECHKA_PLANNER_LLM_URL", "off")
    a, _uid, _vid_mid, toks = _setup_h3_env(app, st, sarness_url)
    # Valid tiny 8x8 PNG
    png_bytes = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAADklEQVR4nGP4z8CAFWAAFSQBAX9w9SAAAAAASUVORK5CYII=")
    local_img = tmp_path / "watch_ref.png"
    local_img.write_bytes(png_bytes)

    with a.c:
        client = _ASGISemechkaClient(app, token=toks["hermes"][1])
        mcp = build_mcp_server(client)

        # 1. SSRF URL blocked
        ssrf = await _call_tool(mcp, "semechka_upload_reference", {"role": "subject", "file_path": "http://169.254.169.254/latest/meta-data"})
        assert ssrf["ok"] is False
        assert ssrf["error"]["code"] == "ssrf_blocked"

        # 2. Local path blocked in streamable-http mode!
        reset_m = current_transport_mode.set("streamable-http")
        try:
            blocked = await _call_tool(mcp, "semechka_upload_reference", {"role": "subject", "file_path": str(local_img)})
            assert blocked["ok"] is False
            assert blocked["error"]["code"] == "local_path_forbidden"
        finally:
            current_transport_mode.reset(reset_m)

        # 3. Role/kind mismatch blocked (image given role='motion')
        mismatch = await _call_tool(mcp, "semechka_upload_reference", {"role": "motion", "file_path": str(local_img)})
        assert mismatch["ok"] is False
        assert mismatch["error"]["code"] == "role_kind_mismatch"

        # 4. Valid local upload in STDIO mode succeeds
        up = await _call_tool(mcp, "semechka_upload_reference", {"role": "subject", "file_path": str(local_img)})
        assert up["ok"] is True
        aid = up["asset_id"]
        assert aid.startswith("ma_")
        assert up["kind"] == "image"

        # 5. Valid base64 upload succeeds in streamable-http mode
        reset_m = current_transport_mode.set("streamable-http")
        try:
            up2 = await _call_tool(mcp, "semechka_upload_reference", {
                "role": "first_frame",
                "content_base64": base64.b64encode(png_bytes).decode(),
                "filename": "frame.png",
            })
            assert up2["ok"] is True
            assert up2["asset_id"].startswith("ma_")
        finally:
            current_transport_mode.reset(reset_m)

        # 6. List assets & retrieve asset with signed download URL + local save_to_path
        listed = await _call_tool(mcp, "semechka_list_assets", {"kind": "image"})
        assert listed["ok"] is True
        assert any(x["asset_id"] == aid for x in listed["assets"])

        saved_dest = tmp_path / "downloaded_watch.png"
        got = await _call_tool(mcp, "semechka_get_asset", {"asset_id": aid, "save_to_path": str(saved_dest)})
        assert got["ok"] is True
        assert "/api/media/assets/" in got["download_url"]
        assert "smk_" not in got["download_url"]  # bearer secret never in URL!
        assert saved_dest.is_file() and saved_dest.read_bytes() == png_bytes

        # 7. Verify signed download URL actually downloads WITHOUT Authorization header
        dl_path = got["download_url"].replace("http://testserver", "")
        r_dl = a.c.get(dl_path)
        assert r_dl.status_code == 200
        assert r_dl.content == png_bytes


@pytest.mark.asyncio
async def test_mcp_single_batch_idempotency_queue_cancel_retry_and_ui_visibility(app, st, sarness_url, monkeypatch):
    """Covers Areas 5, 6, 8, 9, 10, 12, 14, 15, 19, 20: Single + batch + idempotency + ordering + cancel + retry + shared UI visibility."""
    monkeypatch.setenv("SEMECHKA_PLANNER_LLM_URL", "off")
    # Keep jobs queued in Semechka without dispatching to fake backend so we deterministically test queue order/cancel/retry
    async def _noop_dispatch(_st):
        return 0
    monkeypatch.setattr(media_queue, "dispatch_once", _noop_dispatch)

    a, _uid, _vid_mid, toks = _setup_h3_env(app, st, sarness_url)
    with a.c:
        client = _ASGISemechkaClient(app, token=toks["hermes"][1])
        mcp = build_mcp_server(client)

        # 1. Single video submission + idempotent retry deduplication
        j1 = await _call_tool(mcp, "semechka_generate_video", {
            "prompt": "A golden watch rotating on obsidian marble, 10 seconds, 60 FPS",
            "duration_seconds": 10,
            "fps": 60,
            "resolution": "1080p",
            "aspect_ratio": "16:9",
            "idempotency_key": "watch-hero-1",
        })
        assert j1["ok"] is True
        assert j1["job_id"].startswith("mj_")
        assert j1["origin_client"] == "Hermes Agent"
        assert j1["resolved_settings"]["output_fps"] == 60
        assert j1["resolved_settings"]["quality"] == "1080p"

        j1_dup = await _call_tool(mcp, "semechka_generate_video", {
            "prompt": "A golden watch rotating on obsidian marble, 10 seconds, 60 FPS",
            "duration_seconds": 10,
            "fps": 60,
            "resolution": "1080p",
            "aspect_ratio": "16:9",
            "idempotency_key": "watch-hero-1",
        })
        assert j1_dup["job_id"] == j1["job_id"]
        assert j1_dup["deduplicated"] is True

        # 2. Batch submission of 3 videos with ordered dependency chain + idempotent re-submission
        batch = await _call_tool(mcp, "semechka_queue_jobs", {
            "items": [
                {"prompt": "Hero clip 1", "duration_seconds": 5},
                {"prompt": "Hero clip 2", "duration_seconds": 8, "fps": 60},
                {"prompt": "Hero clip 3", "duration_seconds": 10, "resolution": "2K"},
            ],
            "ordered": True,
            "batch_idempotency_key": "hero-batch-001",
        })
        assert batch["ok"] is True
        assert batch["count"] == 3
        assert len(batch["job_ids"]) == 3
        assert batch["batch_id"].startswith("mb_")

        batch_dup = await _call_tool(mcp, "semechka_queue_jobs", {
            "items": [
                {"prompt": "Hero clip 1", "duration_seconds": 5},
                {"prompt": "Hero clip 2", "duration_seconds": 8, "fps": 60},
                {"prompt": "Hero clip 3", "duration_seconds": 10, "resolution": "2K"},
            ],
            "ordered": True,
            "batch_idempotency_key": "hero-batch-001",
        })
        assert batch_dup["job_ids"] == batch["job_ids"]
        assert batch_dup["deduplicated_count"] == 3

        # 3. Verify Semechka Web UI (/api/media/queue using browser session!) sees ALL Hermes-submitted jobs with origin_client badge!
        ui_q = a.get("/api/media/queue?kind=video").json()
        pending_map = {x["id"]: x for x in ui_q["pending"]}
        assert j1["job_id"] in pending_map
        assert pending_map[j1["job_id"]]["origin_client"] == "Hermes Agent"
        for bid in batch["job_ids"]:
            assert bid in pending_map
            assert pending_map[bid]["origin_client"] == "Hermes Agent"

        # 4. Pause on single video job must cleanly report not_pausable
        p_err = await _call_tool(mcp, "semechka_pause_job", {"job_id": j1["job_id"]})
        assert p_err["ok"] is False
        assert p_err["error"]["code"] == "not_pausable"

        # 5. Cancel + retry single job
        can = await _call_tool(mcp, "semechka_cancel_job", {"job_id": j1["job_id"]})
        assert can["ok"] is True
        assert can["status"] == "cancelled"

        ret = await _call_tool(mcp, "semechka_retry_job", {"job_id": j1["job_id"]})
        assert ret["ok"] is True
        assert ret["job_id"] != j1["job_id"]
        assert ret["status"] == "queued"


@pytest.mark.asyncio
async def test_phase2_film_exact_60s_plan_pause_resume_regen_and_restart_recovery(app, st, sarness_url, monkeypatch):
    """Covers Areas 7, 10, 11, 12, 13: 60s exact film plan, auto-project creation, pause/resume, single-shot regenerate, restart recovery, manifest."""
    monkeypatch.setenv("SEMECHKA_PLANNER_LLM_URL", "off")
    a, _uid, _vid_mid, toks = _setup_h3_env(app, st, sarness_url)
    with a.c:
        client = _ASGISemechkaClient(app, token=toks["hermes"][1])
        mcp = build_mcp_server(client)

        # 1. Plan a 60s 1080p 60 FPS film without starting GPU jobs
        planned = await _call_tool(mcp, "semechka_plan_film", {
            "prompt": "A futuristic cyberpunk city at night with rain-slick streets and flying cars",
            "duration_seconds": 60,
            "fps": 60,
            "resolution": "1080p",
            "aspect_ratio": "16:9",
        })
        assert planned["ok"] is True
        plan = planned["plan"]
        assert plan["target_duration_s"] == 60.0
        assert abs(plan["planned_duration_s"] - 60.0) <= 0.1
        assert plan["output_fps"] == 60
        assert plan["resolution"] == "1080p"
        assert len(plan["shots"]) >= 4

        # 2. Generate persistent film autonomously (no project_id needed!)
        film = await _call_tool(mcp, "semechka_generate_film", {
            "prompt": "A futuristic cyberpunk city at night",
            "duration_seconds": 60,
            "fps": 60,
            "resolution": "1080p",
            "aspect_ratio": "16:9",
            "plan": plan,
            "auto_start": True,
            "idempotency_key": "film-cyberpunk-60s",
        })
        assert film["ok"] is True
        fid = film["production_id"]
        assert fid.startswith("fp_")
        assert film["status"] == "running"
        assert film["origin_client"] == "Hermes Agent"
        assert film["resolved_settings"]["output_fps"] == 60
        assert film["resolved_settings"]["resolution"] == "1080p"

        # 3. Pause -> Resume -> Timeline/Manifest
        paused = await _call_tool(mcp, "semechka_pause_job", {"job_id": fid})
        assert paused["ok"] is True and paused["status"] == "paused"

        # Mark shot_1 completed and shot_2 orphaned-running to simulate crash + recovery!
        with st.db.session(write=True) as s:
            nodes = list(s.execute(select(FilmNode).where(FilmNode.film_id == fid).order_by(FilmNode.seq.asc())).scalars())
            shots = [n for n in nodes if n.node_type == "video_shot"]
            shots[0].status = "completed"
            shots[0].output_asset_id = "ma_fake_shot1"
            shots[1].status = "running"
            shots[1].media_job_id = "mj_missing_after_crash"

        recovered = film_engine.recover_on_startup(st)
        assert recovered >= 1
        with st.db.session() as s:
            nodes = list(s.execute(select(FilmNode).where(FilmNode.film_id == fid).order_by(FilmNode.seq.asc())).scalars())
            shots = [n for n in nodes if n.node_type == "video_shot"]
            assert shots[0].status == "completed"  # Completed shot preserved!
            assert shots[1].status == "pending"  # Interrupted shot cleanly requeued!

        resumed = await _call_tool(mcp, "semechka_resume_job", {"job_id": fid})
        assert resumed["ok"] is True and resumed["status"] == "running"

        # 4. Regenerate shot_2 without touching completed shot_1!
        regen = await _call_tool(mcp, "semechka_regenerate_shot", {
            "film_id": fid,
            "shot_id": "shot_2",
            "prompt": "Revised dramatic drone shot weaving between glowing skyscrapers",
        })
        assert regen["ok"] is True
        shots_by_key = {sh["shot_key"]: sh for sh in regen["shots"]}
        assert shots_by_key["shot_1"]["status"] == "completed"
        assert shots_by_key["shot_2"]["status"] == "pending"

        # 5. Film timeline / downloadable manifest
        tl = await _call_tool(mcp, "semechka_get_film_timeline", {"film_id": fid})
        assert tl["ok"] is True
        assert tl["manifest"]["production"]["id"] == fid
        assert tl["manifest"]["production"]["output_fps"] == 60


@pytest.mark.asyncio
async def test_security_auth_scopes_isolation_quota_and_http_mcp_auth(app, st, sarness_url, monkeypatch):
    """Covers Areas 17, 18: Unauthenticated 401 on HTTP /mcp, read-only RBAC 403, per-client job isolation, workload quota 429, token revocation."""
    monkeypatch.setenv("SEMECHKA_PLANNER_LLM_URL", "off")
    async def _noop_dispatch(_st):
        return 0
    monkeypatch.setattr(media_queue, "dispatch_once", _noop_dispatch)

    a, _uid, _vid_mid, toks = _setup_h3_env(app, st, sarness_url)

    # 1. Streamable HTTP MCP endpoint MUST reject unauthenticated & malformed requests with HTTP 401
    http_mcp = create_http_app(semechka_url="http://testserver")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=http_mcp), base_url="http://mcp-test") as hc:
        r_health = await hc.get("/health")
        assert r_health.status_code == 200 and r_health.json()["ok"] is True

        r_unauth = await hc.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert r_unauth.status_code == 401

        r_bad = await hc.post("/mcp", headers={"Authorization": "Bearer wrong-format"}, json={})
        assert r_bad.status_code == 401

    with a.c:
        # 2. Read-only client CANNOT generate, cancel, or upload (HTTP 403 insufficient_scope)
        ro_mcp = build_mcp_server(_ASGISemechkaClient(app, token=toks["ro"][1]))
        ro_caps = await _call_tool(ro_mcp, "semechka_get_capabilities")
        assert ro_caps["ok"] is True
        ro_gen = await _call_tool(ro_mcp, "semechka_generate_video", {"prompt": "unauthorized video"})
        assert ro_gen["ok"] is False
        assert ro_gen["error"]["code"] == "insufficient_scope"

        # 3. Per-client job isolation: Claude (isolate_jobs=True) submits a job, Hermes submits a job;
        #    Claude sees ONLY its own job, while Semechka Web UI sees BOTH!
        hermes_mcp = build_mcp_server(_ASGISemechkaClient(app, token=toks["hermes"][1]))
        claude_mcp = build_mcp_server(_ASGISemechkaClient(app, token=toks["claude"][1]))

        jh = await _call_tool(hermes_mcp, "semechka_generate_video", {"prompt": "Hermes private clip"})
        jc = await _call_tool(claude_mcp, "semechka_generate_video", {"prompt": "Claude isolated clip"})
        assert jh["ok"] and jc["ok"]

        claude_list = await _call_tool(claude_mcp, "semechka_list_jobs", {"job_type": "video"})
        claude_ids = {j["job_id"] for j in claude_list["jobs"]}
        assert jc["job_id"] in claude_ids
        assert jh["job_id"] not in claude_ids  # Isolated!

        claude_cancel_hermes = await _call_tool(claude_mcp, "semechka_cancel_job", {"job_id": jh["job_id"]})
        assert claude_cancel_hermes["ok"] is False and claude_cancel_hermes["error"]["status"] == 404

        # Web UI sees both with clear originating client badges
        ui_q = a.get("/api/media/queue?kind=video").json()
        by_id = {x["id"]: x for x in ui_q["pending"]}
        assert by_id[jh["job_id"]]["origin_client"] == "Hermes Agent"
        assert by_id[jc["job_id"]]["origin_client"] == "Claude Code"

        # 4. Workload quota enforcement (quota_max_queued=2)
        quota_mcp = build_mcp_server(_ASGISemechkaClient(app, token=toks["quota"][1]))
        q1 = await _call_tool(quota_mcp, "semechka_generate_video", {"prompt": "q1"})
        q2 = await _call_tool(quota_mcp, "semechka_generate_video", {"prompt": "q2"})
        q3 = await _call_tool(quota_mcp, "semechka_generate_video", {"prompt": "q3 over quota"})
        assert q1["ok"] and q2["ok"]
        assert q3["ok"] is False and q3["error"]["code"] == "quota_exceeded"

        # 5. Token revocation immediately blocks access (HTTP 401)
        rev = a.delete(f"/api/tokens/{toks['ro'][0]}")
        assert rev.status_code == 200
        ro_after = await _call_tool(ro_mcp, "semechka_get_capabilities")
        assert ro_after["ok"] is False and ro_after["error"]["status"] == 401
