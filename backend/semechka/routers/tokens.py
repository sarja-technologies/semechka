"""Scoped API token management endpoints for external MCP clients and autonomous agents."""
from __future__ import annotations

import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import tokens_svc
from ..deps import Ctx, audit_ctx, current
from ..models_tokens import ApiToken

router = APIRouter(prefix="/api/tokens")


class TokenCreateIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    client_name: str = Field(default="MCP Client", min_length=2, max_length=80)
    preset: Literal["readonly", "autonomous", "custom"] = "autonomous"
    scopes: list[str] | None = None
    quota_max_active: int = Field(default=2, ge=1, le=16)
    quota_max_queued: int = Field(default=20, ge=1, le=100)
    rate_limit_rpm: int = Field(default=120, ge=5, le=600)
    isolate_jobs: bool = False
    expires_days: int | None = Field(default=None, ge=1, le=3650)


@router.get("/me")
def token_me(ctx: Ctx = Depends(current)):
    """Return the active caller's client identity, scopes, and workload quotas."""
    tok = ctx.token
    if tok is None:
        return {
            "auth_type": "session",
            "user_id": ctx.user.id,
            "client_name": "Semechka UI",
            "scopes": list(tokens_svc.ALL_SCOPES),
            "isolate_jobs": False,
            "quota_max_active": None,
            "quota_max_queued": None,
            "rate_limit_rpm": None,
        }
    return {
        "auth_type": "bearer_token",
        "token_id": tok.id,
        "user_id": ctx.user.id,
        "client_name": tok.client_name,
        "scopes": list(tok.scopes or []),
        "isolate_jobs": bool(tok.isolate_jobs),
        "quota_max_active": tok.quota_max_active,
        "quota_max_queued": tok.quota_max_queued,
        "rate_limit_rpm": tok.rate_limit_rpm,
    }


@router.get("")
def list_tokens(ctx: Ctx = Depends(current)):
    if ctx.token is not None:
        raise HTTPException(403, {"code": "forbidden", "message": "Token management requires an interactive Semechka session."})
    rows = ctx.s.execute(
        select(ApiToken).where(ApiToken.user_id == ctx.user.id).order_by(ApiToken.created_at.desc())
    ).scalars().all()
    return {"tokens": [tokens_svc.token_out(r) for r in rows], "available_scopes": list(tokens_svc.ALL_SCOPES)}


@router.post("")
def create_token(body: TokenCreateIn, ctx: Ctx = Depends(current)):
    if ctx.token is not None:
        raise HTTPException(403, {"code": "forbidden", "message": "API tokens cannot mint new tokens."})
    if body.preset == "readonly":
        scopes = list(tokens_svc.READONLY_SCOPES)
    elif body.preset == "autonomous":
        scopes = list(tokens_svc.AGENT_AUTONOMOUS_SCOPES)
    else:
        scopes = body.scopes or list(tokens_svc.READONLY_SCOPES)
    try:
        row, secret = tokens_svc.create_token(
            ctx.s,
            user_id=ctx.user.id,
            name=body.name,
            client_name=body.client_name,
            scopes=scopes,
            quota_max_active=body.quota_max_active,
            quota_max_queued=body.quota_max_queued,
            rate_limit_rpm=body.rate_limit_rpm,
            isolate_jobs=body.isolate_jobs,
            expires_days=body.expires_days,
        )
    except ValueError as e:
        raise HTTPException(422, {"code": "invalid_scope", "message": str(e)}) from None
    audit_ctx(ctx, "token.create", row.id, {"client_name": row.client_name, "scopes": row.scopes})
    ctx.s.commit()
    return {"token": tokens_svc.token_out(row), "secret": secret}


@router.delete("/{tid}")
def revoke_token(tid: str, ctx: Ctx = Depends(current)):
    if ctx.token is not None:
        raise HTTPException(403, {"code": "forbidden", "message": "Token management requires an interactive Semechka session."})
    row = ctx.s.get(ApiToken, tid)
    if row is None or row.user_id != ctx.user.id:
        raise HTTPException(404, {"code": "not_found", "message": "Token not found."})
    row.revoked_at = time.time()
    audit_ctx(ctx, "token.revoke", row.id, {"client_name": row.client_name})
    ctx.s.commit()
    return {"ok": True, "token": tokens_svc.token_out(row)}
