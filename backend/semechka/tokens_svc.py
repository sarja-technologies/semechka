"""Scoped API token lifecycle, sliding-window rate limiting, GPU workload quotas,
per-client job ownership/isolation, idempotency, and signed asset download tickets."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from collections import deque
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select

from .media_models import MediaJob
from .models_film import FilmProduction
from .models_tokens import AgentJobRecord, ApiToken

TOKEN_PREFIX = "smk_"

ALL_SCOPES: tuple[str, ...] = (
    "media:read",
    "media:write",
    "film:read",
    "film:write",
    "assets:read",
    "assets:write",
    "autonomous:submit",
)

READONLY_SCOPES: tuple[str, ...] = (
    "media:read",
    "film:read",
    "assets:read",
)

AGENT_AUTONOMOUS_SCOPES: tuple[str, ...] = ALL_SCOPES

_SECRET_RE = re.compile(r"(smk_[A-Za-z0-9_\-]{12,}|Bearer\s+[A-Za-z0-9_\-\.]{16,})", re.I)


def redact_secrets(text: str) -> str:
    """Ensure bearer tokens or API keys never leak into error messages, logs, or MCP outputs."""
    if not text:
        return ""
    return _SECRET_RE.sub("[REDACTED]", str(text))


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def normalize_scopes(scopes: list[str] | None) -> list[str]:
    if not scopes:
        return list(READONLY_SCOPES)
    clean: list[str] = []
    for sc in scopes:
        s = str(sc or "").strip().lower()
        if s not in ALL_SCOPES:
            raise ValueError(f"Unknown scope '{s}'. Valid scopes: {', '.join(ALL_SCOPES)}")
        if s not in clean:
            clean.append(s)
    return clean


def create_token(
    s,
    *,
    user_id: str,
    name: str,
    client_name: str,
    scopes: list[str] | None = None,
    quota_max_active: int = 2,
    quota_max_queued: int = 20,
    rate_limit_rpm: int = 120,
    isolate_jobs: bool = False,
    expires_days: int | None = None,
) -> tuple[ApiToken, str]:
    """Create a scoped API token. Returns (ApiToken row, plaintext secret shown once)."""
    raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
    clean_scopes = normalize_scopes(scopes)
    now = time.time()
    exp = now + expires_days * 86400 if expires_days and expires_days > 0 else None
    row = ApiToken(
        user_id=user_id,
        name=name.strip()[:120] or client_name.strip()[:120] or "API Token",
        client_name=client_name.strip()[:80] or "API Client",
        token_prefix=raw[:14],
        token_hash=hash_token(raw),
        scopes=clean_scopes,
        quota_max_active=max(1, min(int(quota_max_active), 16)),
        quota_max_queued=max(1, min(int(quota_max_queued), 100)),
        rate_limit_rpm=max(5, min(int(rate_limit_rpm), 600)),
        isolate_jobs=bool(isolate_jobs),
        created_at=now,
        expires_at=exp,
    )
    s.add(row)
    s.flush()
    return row, raw


def token_out(row: ApiToken) -> dict[str, Any]:
    return {
        "id": row.id,
        "user_id": row.user_id,
        "name": row.name,
        "client_name": row.client_name,
        "token_prefix": row.token_prefix,
        "scopes": list(row.scopes or []),
        "quota_max_active": row.quota_max_active,
        "quota_max_queued": row.quota_max_queued,
        "rate_limit_rpm": row.rate_limit_rpm,
        "isolate_jobs": bool(row.isolate_jobs),
        "created_at": row.created_at,
        "expires_at": row.expires_at,
        "last_used_at": row.last_used_at,
        "revoked_at": row.revoked_at,
        "active": row.revoked_at is None and (row.expires_at is None or row.expires_at > time.time()),
    }


def check_rate_limit(st, token: ApiToken) -> None:
    """Per-token sliding 60-second request rate limiter."""
    buckets: dict[str, deque[float]] = st.__dict__.setdefault("api_token_rpm", {})
    q = buckets.setdefault(token.id, deque())
    now = time.monotonic()
    cutoff = now - 60.0
    while q and q[0] < cutoff:
        q.popleft()
    limit = max(5, int(token.rate_limit_rpm or 120))
    if len(q) >= limit:
        raise HTTPException(
            429,
            {"code": "rate_limited", "message": f"Rate limit exceeded ({limit} requests/minute for client '{token.client_name}')."},
            headers={"Retry-After": "10"},
        )
    q.append(now)


def check_workload_quota(s, ctx, *, adding: int = 1) -> None:
    """Enforce per-client queued & active GPU workload quotas for scoped API tokens."""
    tok: ApiToken | None = getattr(ctx, "token", None)
    if tok is None:
        return
    # Count active/queued media jobs created by this user (or this token when isolated)
    if tok.isolate_jobs:
        owned_ids = list(
            s.execute(
                select(AgentJobRecord.target_id).where(
                    AgentJobRecord.user_id == ctx.user.id,
                    AgentJobRecord.client_token_id == tok.id,
                    AgentJobRecord.job_type.in_(("video", "image")),
                )
            ).scalars()
        )
        if owned_ids:
            queued_cnt = s.execute(
                select(func.count()).select_from(MediaJob).where(
                    MediaJob.id.in_(owned_ids),
                    MediaJob.status.in_(("queued", "running")),
                )
            ).scalar() or 0
        else:
            queued_cnt = 0
        active_films = s.execute(
            select(func.count()).select_from(AgentJobRecord).join(
                FilmProduction, FilmProduction.id == AgentJobRecord.target_id
            ).where(
                AgentJobRecord.user_id == ctx.user.id,
                AgentJobRecord.client_token_id == tok.id,
                AgentJobRecord.job_type == "film",
                FilmProduction.status.in_(("running", "assembling")),
            )
        ).scalar() or 0
    else:
        queued_cnt = s.execute(
            select(func.count()).select_from(MediaJob).where(
                MediaJob.user_id == ctx.user.id,
                MediaJob.status.in_(("queued", "running")),
            )
        ).scalar() or 0
        active_films = s.execute(
            select(func.count()).select_from(FilmProduction).where(
                FilmProduction.user_id == ctx.user.id,
                FilmProduction.status.in_(("running", "assembling")),
            )
        ).scalar() or 0

    max_q = max(1, int(tok.quota_max_queued or 20))
    if queued_cnt + adding > max_q:
        raise HTTPException(
            429,
            {
                "code": "quota_exceeded",
                "message": f"Client '{tok.client_name}' has {queued_cnt} queued/active jobs (quota limit: {max_q}). Wait for existing jobs to finish or cancel unused jobs.",
            },
        )
    max_a = max(1, int(tok.quota_max_active or 2))
    if active_films >= max_a and adding > 0 and False:
        # Film quota checked explicitly in check_film_quota
        pass


def check_film_quota(s, ctx) -> None:
    tok: ApiToken | None = getattr(ctx, "token", None)
    if tok is None:
        return
    active_films = s.execute(
        select(func.count()).select_from(FilmProduction).where(
            FilmProduction.user_id == ctx.user.id,
            FilmProduction.status.in_(("running", "assembling")),
        )
    ).scalar() or 0
    max_a = max(1, int(tok.quota_max_active or 2))
    if active_films >= max_a:
        raise HTTPException(
            429,
            {
                "code": "quota_exceeded",
                "message": f"Client '{tok.client_name}' already has {active_films} active film production(s) (limit: {max_a}).",
            },
        )


def client_token_key(ctx) -> str:
    tok = getattr(ctx, "token", None)
    return tok.id if tok is not None else "session"


def client_display_name(ctx) -> str:
    return getattr(ctx, "client_name", None) or "Semechka UI"


def find_idempotent(s, ctx, idempotency_key: str | None) -> AgentJobRecord | None:
    if not idempotency_key or not idempotency_key.strip():
        return None
    key = idempotency_key.strip()[:128]
    return s.execute(
        select(AgentJobRecord).where(
            AgentJobRecord.user_id == ctx.user.id,
            AgentJobRecord.client_token_id == client_token_key(ctx),
            AgentJobRecord.idempotency_key == key,
        )
    ).scalar_one_or_none()


def record_agent_job(
    s,
    ctx,
    *,
    job_type: str,
    target_id: str,
    batch_id: str | None = None,
    idempotency_key: str | None = None,
    priority: int = 0,
    depends_on_id: str | None = None,
) -> AgentJobRecord:
    rec = AgentJobRecord(
        user_id=ctx.user.id,
        client_token_id=client_token_key(ctx),
        client_name=client_display_name(ctx),
        job_type=job_type,
        target_id=target_id,
        batch_id=batch_id[:40] if batch_id else None,
        idempotency_key=idempotency_key.strip()[:128] if idempotency_key and idempotency_key.strip() else None,
        priority=int(priority or 0),
        depends_on_id=depends_on_id,
    )
    s.add(rec)
    s.flush()
    return rec


def visible_target_ids_for_ctx(s, ctx, job_type: str | tuple[str, ...]) -> set[str] | None:
    """Return None when caller can see all user jobs, or a set of allowed target_ids when token has isolate_jobs=True."""
    tok: ApiToken | None = getattr(ctx, "token", None)
    if tok is None or not tok.isolate_jobs:
        return None
    types = (job_type,) if isinstance(job_type, str) else tuple(job_type)
    rows = s.execute(
        select(AgentJobRecord.target_id).where(
            AgentJobRecord.user_id == ctx.user.id,
            AgentJobRecord.client_token_id == tok.id,
            AgentJobRecord.job_type.in_(types),
        )
    ).scalars().all()
    return set(rows)


def assert_can_access_target(s, ctx, job_type: str | tuple[str, ...], target_id: str) -> None:
    allowed = visible_target_ids_for_ctx(s, ctx, job_type)
    if allowed is not None and target_id not in allowed:
        raise HTTPException(404, {"code": "not_found", "message": "Not found."})


def lookup_client_meta(s, target_ids: list[str]) -> dict[str, dict[str, Any]]:
    if not target_ids:
        return {}
    rows = s.execute(select(AgentJobRecord).where(AgentJobRecord.target_id.in_(target_ids))).scalars().all()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        out[r.target_id] = {
            "origin_client": r.client_name,
            "client_token_id": r.client_token_id if r.client_token_id != "session" else None,
            "batch_id": r.batch_id,
            "idempotency_key": r.idempotency_key,
            "priority": r.priority,
            "depends_on_id": r.depends_on_id,
        }
    return out


# ---- Short-lived signed asset download tickets (no bearer key in URL!) -------------------------------------

def make_download_ticket(st, *, user_id: str, asset_id: str, ttl_seconds: int = 900) -> tuple[str, float]:
    """Create a short-lived HMAC-signed download ticket for one specific asset owned by user_id."""
    exp = int(time.time()) + max(60, min(ttl_seconds, 3600))
    payload = f"{asset_id}:{user_id}:{exp}"
    sig = st.vault.mac(payload, "asset-download-ticket")[:32]
    return f"{exp}.{sig}", float(exp)


def verify_download_ticket(st, *, user_id: str, asset_id: str, ticket: str) -> bool:
    if not ticket or "." not in ticket:
        return False
    exp_s, _, sig = ticket.partition(".")
    try:
        exp = int(exp_s)
    except ValueError:
        return False
    if exp < int(time.time()):
        return False
    expected = st.vault.mac(f"{asset_id}:{user_id}:{exp}", "asset-download-ticket")[:32]
    return hmac.compare_digest(sig, expected)
