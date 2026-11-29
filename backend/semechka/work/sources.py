"""The research source ledger: wk_sources (what was read, when, with which hash) and wk_run_cache (replay determinism).

Conventions other modules rely on:
  * Everything a run read is a wk_sources row with a per-run citation number meta["n"] (1, 2, 3 ... by first use, never
    reused or renumbered). Reports cite [n]; compile_report resolves [n] through this ledger.
  * Encrypted columns use the profile vault purpose `wp:<profile_id>:content` (a source belongs to the profile that read it).
  * Extracted text of a source is kept in wk_run_cache under key `t:<source_id>` so cross_reference can verify claims against
    what was actually read, after a restart too. wk_sources.text_ref = "runcache:t:<source_id>".
  * Search/fetch results are cached under `sha1(tool + normalised args)` so a replay after a restart returns the same pages.

All functions are synchronous and take an open SQLAlchemy session `s` (callers choose read or write); they never commit.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select

from ..models import now
from .models import WkRunCache, WkSource

MAX_TEXT_CHARS = 600_000      # extracted text kept per source (cross_reference reads it; the model never sees more than a page)
MAX_SNIPPET_CHARS = 2000      # wk_sources.snippet_enc is documented as <= 2 KB


def _purpose(profile_id: str) -> str:
    return f"wp:{profile_id}:content"


def _enc(st, profile_id: str, text: str) -> str:
    return st.vault.encrypt(text, _purpose(profile_id))


def _dec(st, profile_id: str, blob: str) -> str:
    return st.vault.decrypt(blob, _purpose(profile_id)) if blob else ""


# ---------------------------------------------------------------------------------------------------------------------------
# Run cache (replay determinism)
# ---------------------------------------------------------------------------------------------------------------------------

def cache_key(tool: str, args: dict) -> str:
    """sha1(tool + normalised args): keys sorted, None dropped, so equivalent calls share an entry."""
    norm = json.dumps({k: v for k, v in sorted(args.items()) if v is not None}, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), default=str)
    return hashlib.sha1(f"{tool}\n{norm}".encode()).hexdigest()


def _cache_raw_get(st, s, run_id: str, profile_id: str, key: str) -> str | None:
    row = s.get(WkRunCache, (run_id, key))
    return _dec(st, profile_id, row.value_enc) if row is not None else None


def _cache_raw_put(st, s, run_id: str, profile_id: str, key: str, text: str) -> None:
    row = s.get(WkRunCache, (run_id, key))
    if row is None:
        s.add(WkRunCache(run_id=run_id, key=key, value_enc=_enc(st, profile_id, text), created_at=now()))
    else:
        row.value_enc = _enc(st, profile_id, text)
    s.flush()


def cache_get(st, s, *, run_id: str, profile_id: str, tool: str, args: dict) -> Any | None:
    """The cached JSON value for this tool call in this run, or None."""
    raw = _cache_raw_get(st, s, run_id, profile_id, cache_key(tool, args))
    return None if raw is None else json.loads(raw)


def cache_put(st, s, *, run_id: str, profile_id: str, tool: str, args: dict, value: Any) -> str:
    """Store a JSON-serialisable value; returns the cache key. First write wins for determinism (replays must see the same)."""
    key = cache_key(tool, args)
    if s.get(WkRunCache, (run_id, key)) is None:
        _cache_raw_put(st, s, run_id, profile_id, key, json.dumps(value, ensure_ascii=False, default=str))
    return key


def blob_put(st, s, *, run_id: str, profile_id: str, key: str, text: str) -> None:
    """Store a named text blob (extracted page text, screenshot as base64, compiled report)."""
    _cache_raw_put(st, s, run_id, profile_id, key[:64], text)


def blob_get(st, s, *, run_id: str, profile_id: str, key: str) -> str | None:
    return _cache_raw_get(st, s, run_id, profile_id, key[:64])


def text_key(source_id: str) -> str:
    return f"t:{source_id}"


def source_text(st, s, row: WkSource) -> str:
    """The extracted text kept for a source ('' if none)."""
    if not row.run_id:
        return ""
    return blob_get(st, s, run_id=row.run_id, profile_id=row.profile_id, key=text_key(row.id)) or ""


# ---------------------------------------------------------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------------------------------------------------------

def _site(url: str) -> str:
    h = (urlsplit(url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def citation_number(row: WkSource) -> int | None:
    n = (row.meta or {}).get("n")
    return int(n) if isinstance(n, int) else None


def record_source_ex(st, s, *, run_id: str | None, profile_id: str, project_id: str | None, agent_id: str | None, url: str,
                     final_url: str = "", title: str = "", kind: str = "web", status_code: int | None = None,
                     content_sha256: str = "", snippet: str = "", meta: dict | None = None,
                     text: str | None = None) -> tuple[WkSource, bool]:
    """record_source that also says whether the row is new (True) or an existing duplicate (False)."""
    meta = dict(meta or {})
    final = final_url or url
    q = select(WkSource).where(WkSource.run_id == run_id, WkSource.final_url == final,
                               WkSource.content_sha256 == content_sha256)
    existing = s.execute(q).scalars().first()
    if existing is not None:
        return existing, False
    if "skipped" not in meta:
        if run_id is not None:
            used = [citation_number(r) or 0 for r in s.execute(select(WkSource).where(WkSource.run_id == run_id)).scalars()]
            meta["n"] = max(used, default=0) + 1
        else:
            meta["n"] = None
    row = WkSource(run_id=run_id, profile_id=profile_id, project_id=project_id, agent_id=agent_id, url=url[:2000],
                   final_url=final[:2000], title=(title or "")[:500], site=_site(final)[:200], kind=kind,
                   retrieved_at=now(), status_code=status_code, content_sha256=content_sha256,
                   snippet_enc=_enc(st, profile_id, (snippet or "")[:MAX_SNIPPET_CHARS]), meta=meta)
    s.add(row)
    s.flush()
    if text and run_id:
        blob_put(st, s, run_id=run_id, profile_id=profile_id, key=text_key(row.id), text=text[:MAX_TEXT_CHARS])
        row.text_ref = f"runcache:{text_key(row.id)}"
        s.flush()
    return row, True


def record_source(st, s, *, run_id: str | None, profile_id: str, project_id: str | None, agent_id: str | None, url: str,
                  final_url: str = "", title: str = "", kind: str = "web", status_code: int | None = None,
                  content_sha256: str = "", snippet: str = "", meta: dict | None = None,
                  text: str | None = None) -> WkSource:
    """Record a source read by an agent. Deduplicated per run by (final_url, content_sha256): reading the same page again
    returns the existing row (same citation number). A row whose meta has "skipped" (robots/policy refusal) is kept for the
    audit trail but receives no citation number. `text` (extracted text) is stored for cross_reference when given."""
    return record_source_ex(st, s, run_id=run_id, profile_id=profile_id, project_id=project_id, agent_id=agent_id, url=url,
                            final_url=final_url, title=title, kind=kind, status_code=status_code,
                            content_sha256=content_sha256, snippet=snippet, meta=meta, text=text)[0]


def list_sources(st, s, run_id: str | None = None, project_id: str | None = None, *, profile_id: str | None = None,
                 include_skipped: bool = False) -> list[WkSource]:
    """Sources of a run and/or project, ordered by citation number. At least one scope is required: an unscoped listing
    would cross profile boundaries, so it is refused."""
    if run_id is None and project_id is None:
        raise ValueError("list_sources needs run_id or project_id")
    q = select(WkSource)
    if run_id is not None:
        q = q.where(WkSource.run_id == run_id)
    if project_id is not None:
        q = q.where(WkSource.project_id == project_id)
    if profile_id is not None:
        q = q.where(WkSource.profile_id == profile_id)
    rows = list(s.execute(q).scalars())
    if not include_skipped:
        rows = [r for r in rows if "skipped" not in (r.meta or {})]
    rows.sort(key=lambda r: (citation_number(r) or 10**9, r.created_at, r.id))
    return rows


def source_by_number(s, run_id: str, n: int) -> WkSource | None:
    for r in s.execute(select(WkSource).where(WkSource.run_id == run_id)).scalars():
        if citation_number(r) == n:
            return r
    return None


def resolve_refs(s, run_id: str, refs: list[Any]) -> tuple[list[WkSource], list[str]]:
    """Resolve citation numbers (3, "3", "[3]") or source ids ("wks_...") of this run. Returns (rows, unresolved refs)."""
    by_n: dict[int, WkSource] = {}
    by_id: dict[str, WkSource] = {}
    for r in s.execute(select(WkSource).where(WkSource.run_id == run_id)).scalars():
        by_id[r.id] = r
        if citation_number(r) is not None:
            by_n[citation_number(r)] = r  # type: ignore[index]
    rows: list[WkSource] = []
    bad: list[str] = []
    for ref in refs:
        t = str(ref).strip().strip("[]")
        row = by_id.get(t) if not t.isdigit() else by_n.get(int(t))
        if row is None:
            bad.append(str(ref))
        elif row not in rows:
            rows.append(row)
    return rows, bad


def source_view(st, row: WkSource, *, with_snippet: bool = True) -> dict:
    """Plain dict for tools and the UI (decrypts the snippet)."""
    m = row.meta or {}
    d = {"n": citation_number(row), "id": row.id, "url": row.final_url or row.url, "title": row.title, "site": row.site,
         "kind": row.kind, "retrieved_at": row.retrieved_at, "status_code": row.status_code,
         "sha256": row.content_sha256, "meta": {k: v for k, v in m.items() if k != "n"}}
    if with_snippet:
        d["snippet"] = _dec(st, row.profile_id, row.snippet_enc)
    return d


# ---------------------------------------------------------------------------------------------------------------------------
# cross_reference: evidence-based verification by lexical search over the stored texts
# ---------------------------------------------------------------------------------------------------------------------------

_STOP = frozenset("""a an and are as at be been but by can could did do does for from had has have he her his how i if in into is
it its may might more most no not of on or our she should so some such than that the their then there these they this those to
was we were what when where which while who will with would you your about after all also any been being both each few just
many much only other over same than too very""".split())
_WORD = re.compile(r"[\w][\w'.%-]*", re.UNICODE)
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])|\n{2,}")


def key_terms(claim: str) -> list[str]:
    """Distinct lower-case content words and numbers of a claim, longest-first order not significant."""
    out: list[str] = []
    for w in _WORD.findall(claim.lower()):
        w = w.strip(".'-")
        if (len(w) >= 3 or any(c.isdigit() for c in w)) and w not in _STOP and w not in out:
            out.append(w)
    return out


def find_support(st, s, *, run_id: str, profile_id: str, claim: str, limit: int = 8, per_source: int = 2) -> dict:
    """Search the texts stored for this run's sources for sentences that support or mention the claim.

    Returns {"terms": [...], "hits": [{n, source_id, url, title, sentence, page, score, matched}], "searched": int,
    "without_text": [n...]}. A hit needs at least half of the key terms (min 2) in one sentence; every number of the claim must appear in
    the sentence (a changed figure is the usual way a claim goes wrong) and counts double. Purely lexical: it finds evidence to read, it does not judge it."""
    terms = key_terms(claim)
    rows = list_sources(st, s, run_id=run_id, profile_id=profile_id)
    hits: list[dict] = []
    missing: list[int] = []
    if not terms:
        return {"terms": [], "hits": [], "searched": len(rows), "without_text": []}
    numeric = [t for t in terms if any(c.isdigit() for c in t)]
    need = max(2, (len(terms) + 1) // 2) if len(terms) >= 2 else 1
    for r in rows:
        text = source_text(st, s, r)
        if not text:
            missing.append(citation_number(r) or 0)
            continue
        found: list[dict] = []
        for page_no, page in enumerate(text.split("\x0c"), start=1):
            for sent in _SENT.split(page):
                sl = sent.lower()
                if len(sl) < 20:
                    continue
                matched = [t for t in terms if t in sl]
                if any(t not in matched for t in numeric):      # a different figure or year is not support
                    continue
                score = sum(2 if any(c.isdigit() for c in t) else 1 for t in matched)
                if len(matched) >= need:
                    found.append({"n": citation_number(r), "source_id": r.id, "url": r.final_url or r.url, "title": r.title,
                                  "sentence": " ".join(sent.split())[:400],
                                  "page": page_no if "\x0c" in text else None, "score": score, "matched": matched})
        found.sort(key=lambda h: -h["score"])
        hits += found[:per_source]
    hits.sort(key=lambda h: (-h["score"], h["n"] or 0))
    return {"terms": terms, "hits": hits[:limit], "searched": len(rows), "without_text": missing}
