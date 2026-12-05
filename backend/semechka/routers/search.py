"""Encrypted-respecting Universal Spotlight Search API (`GET /api/search`, `POST /api/search/refresh`)."""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, Query

from .. import search_svc
from ..deps import Ctx, current

router = APIRouter(prefix="/api/search")


@router.get("")
def search(
    q: str = "",
    types: str | None = None,
    limit: int = Query(default=30),
    ctx: Ctx = Depends(current),
):
    t0 = time.perf_counter()
    clamped = max(1, min(100, limit))
    type_filter = search_svc.parse_types(types)
    counts, results = search_svc.search(
        ctx.st,
        ctx.s,
        ctx.user,
        ctx.principal,
        q,
        types=type_filter,
        limit=clamped,
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "query": q,
        "elapsed_ms": elapsed_ms,
        "counts": counts,
        "results": results,
    }


@router.post("/refresh")
def refresh(ctx: Ctx = Depends(current)):
    search_svc.invalidate(ctx.st, user_id=ctx.user.id)
    return {"ok": True, "invalidated": True}
