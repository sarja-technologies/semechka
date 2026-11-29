"""Knowledge for Work profiles and projects: ingest (extract, chunk, embed), index and hybrid retrieval.

Privacy design (same as the older knowledge stack): chunk text and vectors are encrypted at rest with the per-profile vault
purposes `wp:<profile_id>:content` and `wp:<profile_id>:vec`; plaintext FTS never touches the disk. Searching builds, per profile
and only from rows that pass the SQL filter on `profile_id` BEFORE any decryption, an in-memory index:
  * FTS5 `porter unicode61` (English stemming, accents folded) and FTS5 `trigram` (substring recall: Russian word forms, codes),
  * a float32 matrix of unit vectors (brute-force cosine; the model name is tracked so vectors of another model are ignored).
A query ranks each list, fuses them with weighted reciprocal-rank fusion, then picks with MMR (diversity) and a per-source cap.
A profile's index object is never shared with another profile, so a lexical cache hit cannot contain foreign passages.

Without an embedding service the search is lexical only and says so (`SearchResult.semantic` is False, with a note).
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from html.parser import HTMLParser

import numpy as np
from sqlalchemy import delete, func, select

from .. import audit, embed_svc, extract_svc, files_svc
from ..knowledge_svc import STOPWORDS
from ..models import now, uid
from .gate import WorkError
from .models import WorkChunk, WorkProfile, WorkSource
from .profiles import ProfileScope, dec_profile, enc_profile, limit_value
from .storage import StorageError, get_storage

log = logging.getLogger("semechka.work.knowledge")

TARGET_TOKENS = 350          # chunk size aimed at
OVERLAP_RATIO = 0.15         # share of a chunk repeated at the start of the next one
HARD_MAX_TOKENS = 600        # nothing is emitted above this (long paragraphs are split)
W_LEX, W_TRI, W_DENSE = 1.0, 0.7, 1.2     # RRF weights
RRF_K = 60
MMR_LAMBDA = 0.7
PER_SOURCE_CAP = 3
POOL = 40
MAX_CACHE_BYTES = 256 * 1024 * 1024
MAX_TEXT_CHARS = 5_000_000

# ---------------------------------------------------------------------------------------------------------------------------
# Token estimate and chunking
# ---------------------------------------------------------------------------------------------------------------------------
_CYR = re.compile(r"[Ѐ-ӿ]")
_CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯]")
_WORD = re.compile(r"\w+", re.UNICODE)


def est_tokens(text: str) -> int:
    """A model-independent token estimate: Latin ~3.8 chars/token, Cyrillic ~2.4, CJK ~1 per character."""
    if not text:
        return 0
    cyr, cjk = len(_CYR.findall(text)), len(_CJK.findall(text))
    return max(1, math.ceil((len(text) - cyr - cjk) / 3.8 + cyr / 2.4 + cjk))


@dataclass
class Chunk:
    loc: str
    text: str
    tokens: int


_SENT = re.compile(r"(?<=[.!?…])\s+|\n")
_HEAD = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def _split_long(unit: str, limit: int) -> list[str]:
    """Split text above `limit` tokens into sentences, and sentences above it into word windows."""
    out: list[str] = []
    for sent in (x.strip() for x in _SENT.split(unit)):
        if not sent:
            continue
        if est_tokens(sent) <= limit:
            out.append(sent)
            continue
        words, cur = sent.split(), []
        for w in words:
            cur.append(w)
            if est_tokens(" ".join(cur)) >= limit:
                out.append(" ".join(cur))
                cur = []
        if cur:
            out.append(" ".join(cur))
    return out


def chunk_segments(segments: list[tuple[str, str]], *, target: int = TARGET_TOKENS, hard_max: int = HARD_MAX_TOKENS,
                   overlap: float = OVERLAP_RATIO) -> list[Chunk]:
    """Token-aware, structure-aware chunks. Segments are (location label, text) from extract_svc; a Markdown heading path is
    added to the location. Paragraphs stay whole when they fit; fenced code is kept together while it fits; the last
    ~15% of a chunk is repeated at the start of the next one (same segment only)."""
    out: list[Chunk] = []
    for seg_loc, text in segments:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        units: list[tuple[str, str]] = []     # (heading path at this unit, text)
        path: list[tuple[int, str]] = []
        for i, part in enumerate(re.split(r"(```.*?```)", text, flags=re.S)):
            if i % 2 == 1:                        # a fenced code block stays one unit while it fits
                hp = " > ".join(t for _, t in path)
                units += [(hp, u) for u in (_split_long(part, target) if est_tokens(part) > hard_max else [part])]
                continue
            for para in re.split(r"\n\s*\n", part):
                para = para.strip()
                if not para:
                    continue
                m = _HEAD.match(para.split("\n", 1)[0])
                if m:
                    lvl = len(m.group(1))
                    path = [(l, t) for l, t in path if l < lvl] + [(lvl, m.group(2))]
                hp = " > ".join(t for _, t in path)
                units += [(hp, u) for u in (_split_long(para, target) if est_tokens(para) > hard_max else [para])]
        cur: list[tuple[str, str, int]] = []   # (heading path, text, tokens)
        total = 0

        def emit() -> None:
            body = "\n\n".join(t for _, t, _ in cur).strip()
            if body:
                hp = next((h for h, _, _ in reversed(cur) if h), "")
                loc = " · ".join(x for x in (seg_loc, hp) if x)
                out.append(Chunk(loc, body, est_tokens(body)))

        for hp, u in units:
            ut = est_tokens(u)
            if cur and total + ut > target:
                emit()
                keep: list[tuple[str, str, int]] = []
                acc = 0
                for item in reversed(cur):
                    if acc + item[2] > target * overlap:
                        break
                    keep.insert(0, item)
                    acc += item[2]
                if not keep and cur:              # units are bigger than the overlap: repeat the last sentence(s) instead
                    tail: list[str] = []
                    for sent in reversed([x for x in _SENT.split(cur[-1][1]) if x.strip()]):
                        if est_tokens(" ".join([sent] + tail)) > target * overlap:
                            break
                        tail.insert(0, sent.strip())
                    if tail:
                        keep = [(cur[-1][0], " ".join(tail), est_tokens(" ".join(tail)))]
                        acc = keep[0][2]
                cur, total = keep, acc
            cur.append((hp, u, ut))
            total += ut
        if cur:
            emit()
    # an overlap-only tail repeats the previous chunk's end: drop it
    cleaned: list[Chunk] = []
    for c in out:
        if cleaned and c.text in cleaned[-1].text:
            continue
        cleaned.append(c)
    return cleaned


# ---------------------------------------------------------------------------------------------------------------------------
# Extraction (adds HTML to extract_svc)
# ---------------------------------------------------------------------------------------------------------------------------
class _Html(HTMLParser):
    SKIP = {"script", "style", "noscript", "template", "svg", "head"}
    BLOCK = {"p", "div", "br", "li", "tr", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "blockquote", "table"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        if tag in self.SKIP:
            self.skip += 1
        if tag in self.BLOCK:
            self.parts.append("\n\n" if tag.startswith("h") or tag in ("p", "div", "section", "article", "table") else "\n")
        if tag.startswith("h") and len(tag) == 2 and tag[1].isdigit():
            self.parts.append("#" * int(tag[1]) + " ")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if not self.skip:
            self.parts.append(data)


def extract_html(data: bytes) -> tuple[list[tuple[str, str]], str]:
    p = _Html()
    p.feed(extract_svc._decode(data)[:MAX_TEXT_CHARS])
    text = re.sub(r"[ \t]+", " ", "".join(p.parts))
    text = re.sub(r"\n[ \t]+", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        raise extract_svc.Unreadable("This page has no readable text.")
    return [("", text)], p.title.strip()


def extract_any(filename: str, data: bytes, kind: str = "file") -> tuple[list[tuple[str, str]], str, str]:
    """-> (segments, extractor name, mime). Raises WorkError with an honest reason."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    try:
        if kind == "note":
            return [("", data.decode("utf-8"))], "text", "text/markdown"
        k, mime = files_svc.vet_upload(filename, data)
        if ext in ("html", "htm"):
            segs, _t = extract_html(data)
            return segs, "html", "text/html"
        ex = extract_svc.extract(filename, k, data)
        return ex.segments, ex.extractor, mime
    except extract_svc.Unsupported as e:
        raise WorkError("unsupported", str(e), 422) from None
    except extract_svc.Unreadable as e:
        raise WorkError("unreadable", str(e), 422) from None
    except UnicodeDecodeError:
        raise WorkError("unreadable", "That text is not valid UTF-8.", 422) from None
    except Exception as e:  # files_svc.TenancyError and parser errors: message is written for people
        code, msg = getattr(e, "code", None), getattr(e, "message", None)
        if code and msg:
            raise WorkError("unsupported", msg, 422) from None
        log.warning("knowledge extraction failed: %s", type(e).__name__)
        raise WorkError("unreadable", "This file could not be read.", 422) from None


# ---------------------------------------------------------------------------------------------------------------------------
# Vectors at rest
# ---------------------------------------------------------------------------------------------------------------------------
def seal_vec(st, profile_id: str, bind: str, vec: np.ndarray, model: str) -> str:
    raw = st.vault.encrypt_bytes(vec.astype(np.float32).tobytes(), f"wp:{profile_id}:vec", bind)
    m = base64.urlsafe_b64encode(model.encode()).decode()
    return f"{m}.{len(vec)}.{base64.urlsafe_b64encode(raw).decode()}"


def unseal_vec(st, profile_id: str, bind: str, token: str) -> tuple[str, np.ndarray]:
    m, dims, raw = token.split(".", 2)
    data = st.vault.decrypt_bytes(base64.urlsafe_b64decode(raw), f"wp:{profile_id}:vec", bind)
    v = np.frombuffer(data, dtype=np.float32)
    if len(v) != int(dims):
        raise ValueError("vector size mismatch")
    return base64.urlsafe_b64decode(m).decode(), v


# ---------------------------------------------------------------------------------------------------------------------------
# Ingest
# ---------------------------------------------------------------------------------------------------------------------------
@dataclass
class Prepared:
    kind: str
    title: str
    filename: str
    mime: str
    data: bytes
    extractor: str
    chunks: list[Chunk]
    text_chars: int
    vectors: np.ndarray | None = None
    model: str | None = None
    notes: list[str] = field(default_factory=list)


def embed_settings(st, s):
    """(cfg, why_not) from the settings only: no network (safe inside a write transaction)."""
    try:
        cfg = embed_svc.config(st, s)
    except Exception:
        return None, "Semantic search is unavailable (the embedding settings could not be read)."
    if cfg is None:
        return None, "Semantic search is not configured; passages are searchable by keywords only."
    return cfg, ""


def _healthy(st, cfg):
    if not embed_svc.healthy(st, cfg):
        return None, "The embedding service is not answering; passages are searchable by keywords only until it is reindexed."
    return cfg, ""


def embed_config(st, s):
    """(cfg, why_not): the embedding config when the service is configured and answering, else None and a short reason.
    Calls the embedding service's health check (network, cached): never inside a write transaction."""
    cfg, why = embed_settings(st, s)
    return _healthy(st, cfg) if cfg is not None else (None, why)


def embed_config_fresh(st):
    """embed_config with its own short read session (for a worker thread: settings read, session closed, then the network)."""
    with st.db.session() as s:
        cfg, why = embed_settings(st, s)
    return _healthy(st, cfg) if cfg is not None else (None, why)


def query_embedding(st, cfg, why: str, query: str) -> tuple:
    """-> (cfg | None, query vector | None, why_not) for search(embedding=...). The network part of a search: call it with no
    transaction open, then search inside the transaction. cfg/why come from embed_settings."""
    if cfg is None:
        return None, None, why
    cfg, why = _healthy(st, cfg)
    if cfg is None:
        return None, None, why
    try:
        return cfg, embed_svc.embed(st, cfg, [query[:2000]], query=True)[0], ""
    except embed_svc.EmbedUnavailable:
        return None, None, "The embedding service failed; keyword search only."


def _embed_text(title: str, c: Chunk) -> str:
    return "\n".join(x for x in (title, c.loc, c.text) if x)


def prepare(st, cfg, *, filename: str, data: bytes, title: str = "", kind: str = "file") -> Prepared:
    """Extract, chunk and (when `cfg` is given) embed. No database access, so it can run outside any transaction."""
    if not data:
        raise WorkError("empty", "That file is empty.", 422)
    segs, extractor, mime = extract_any(filename, data, kind)
    chars = sum(len(t) for _, t in segs)
    chunks = chunk_segments(segs)
    if not chunks:
        raise WorkError("empty", "No text could be read from this file.", 422)
    title = (title or filename or "Untitled").strip()[:300]
    p = Prepared(kind, title, filename, mime, data, extractor, chunks, chars)
    if cfg is None:
        p.notes.append("Not embedded yet: keyword search only.")
        return p
    try:
        p.vectors = embed_svc.embed(st, cfg, [_embed_text(title, c) for c in chunks])
        p.model = cfg.model
    except embed_svc.EmbedUnavailable:
        p.notes.append("The embedding service failed on this file; keyword search only (use Reindex to retry).")
    return p


def _project_ok(s, scope: ProfileScope, project_id: str | None) -> None:
    from .models import WorkProject
    if project_id is not None:
        pj = s.get(WorkProject, project_id)
        if pj is None or pj.profile_id != scope.profile_id:
            raise WorkError("not_found", "Project not found.", 404)


def store(st, s, scope: ProfileScope, p: Prepared, *, project_id: str | None, created_by: str,
          source: WorkSource | None = None) -> WorkSource:
    """Write blob, source row and chunk rows (needs a writer session). `source` given = re-index that source in place."""
    _project_ok(s, scope, project_id)
    pid = scope.profile_id
    sha = hashlib.sha256(p.data).hexdigest()
    if source is None:
        dup = s.execute(select(WorkSource.id).where(WorkSource.profile_id == pid, WorkSource.project_id == project_id,
                                                     WorkSource.sha256 == sha)).first()
        if dup:
            raise WorkError("duplicate", "This content is already in the knowledge base.", 409)
    have = s.execute(select(func.count()).select_from(WorkChunk).where(WorkChunk.profile_id == pid)).scalar() or 0
    if source is not None:
        have -= s.execute(select(func.count()).select_from(WorkChunk).where(WorkChunk.source_id == source.id)).scalar() or 0
    cap = limit_value(st, s, "work2.knowledge.max_chunks_per_profile", 50000)
    if have + len(p.chunks) > cap:
        raise WorkError("limit", f"This profile can hold {cap} passages; this file would exceed that.", 413)
    if source is None:
        source = WorkSource(profile_id=pid, project_id=project_id, kind=p.kind, created_by=created_by)
        s.add(source)
        s.flush()
        try:
            source.blob_ref = get_storage(st).put(f"wp/{pid}/sources/{source.id}", p.data)
        except StorageError as e:
            raise WorkError(e.code, e.message, 413 if e.code == "too_large" else 500) from None
    else:
        s.execute(delete(WorkChunk).where(WorkChunk.source_id == source.id))
    source.title, source.filename, source.mime = p.title, p.filename, p.mime
    source.size, source.sha256, source.text_chars = len(p.data), sha, p.text_chars
    source.status, source.error = "indexed", ""
    rows: list[WorkChunk] = []
    for i, c in enumerate(p.chunks):
        rows.append(WorkChunk(source_id=source.id, profile_id=pid, project_id=project_id, n=i,
                              text_enc=enc_profile(st, pid, c.text), loc_enc=enc_profile(st, pid, c.loc) if c.loc else "",
                              tokens=c.tokens))
    s.add_all(rows)
    s.flush()
    if p.vectors is not None and p.model:
        for r, v in zip(rows, p.vectors):
            r.embedding_enc = seal_vec(st, pid, f"chunk:{r.id}", v, p.model)
    invalidate(st, pid)
    return source


def delete_source(st, s, scope: ProfileScope, source_id: str) -> None:
    src = get_source(s, scope, source_id)
    s.execute(delete(WorkChunk).where(WorkChunk.source_id == src.id))
    ref = src.blob_ref
    s.delete(src)
    s.flush()
    if ref:
        try:
            get_storage(st).delete(ref)
        except StorageError:
            pass
    invalidate(st, scope.profile_id)


def get_source(s, scope: ProfileScope, source_id: str) -> WorkSource:
    src = s.get(WorkSource, source_id)
    if src is None or src.profile_id != scope.profile_id:
        raise WorkError("not_found", "Knowledge item not found.", 404)
    return src


def source_text(st, src: WorkSource) -> bytes:
    try:
        return get_storage(st).get(src.blob_ref)
    except StorageError as e:
        raise WorkError(e.code, e.message, 404 if e.code == "missing" else 500) from None


def list_sources(st, s, scope: ProfileScope, *, project_id: str | None = None) -> list[dict]:
    """Profile-wide sources (project_id None) or one project's own sources."""
    pid = scope.profile_id
    q = select(WorkSource).where(WorkSource.profile_id == pid, WorkSource.project_id == project_id).order_by(WorkSource.created_at.desc())
    srcs = s.execute(q).scalars().all()
    counts = {sid: (n, e) for sid, n, e in s.execute(
        select(WorkChunk.source_id, func.count(), func.count(WorkChunk.embedding_enc)).where(WorkChunk.profile_id == pid)
        .group_by(WorkChunk.source_id)).all()}
    return [{"id": x.id, "kind": x.kind, "title": x.title, "filename": x.filename, "mime": x.mime, "size": x.size,
             "status": x.status, "error": x.error, "text_chars": x.text_chars, "project_id": x.project_id,
             "passages": counts.get(x.id, (0, 0))[0], "embedded": counts.get(x.id, (0, 0))[1], "created_at": x.created_at}
            for x in srcs]


def source_view(s, src: WorkSource) -> dict:
    n, e = s.execute(select(func.count(), func.count(WorkChunk.embedding_enc)).where(WorkChunk.source_id == src.id)).one()
    return {"id": src.id, "kind": src.kind, "title": src.title, "filename": src.filename, "mime": src.mime, "size": src.size,
            "status": src.status, "error": src.error, "text_chars": src.text_chars, "project_id": src.project_id,
            "passages": n, "embedded": e, "created_at": src.created_at}


# ---------------------------------------------------------------------------------------------------------------------------
# Index and cache
# ---------------------------------------------------------------------------------------------------------------------------
@dataclass
class Hit:
    chunk_id: int
    source_id: str
    source_title: str
    profile_id: str
    project_id: str | None
    n: int
    loc: str
    text: str
    tokens: int
    score: float
    mode: str                  # keyword | semantic | hybrid
    granted: bool = False      # came from another profile through a cross-profile grant


@dataclass
class SearchResult:
    hits: list[Hit]
    mode: str                  # keyword | hybrid
    semantic: bool             # False = embeddings were not used (flag shown to people)
    notes: list[str] = field(default_factory=list)


def _terms(q: str, limit: int = 24) -> list[str]:
    seen, out = set(), []
    for t in _WORD.findall(q.lower()):
        if t not in seen and t not in STOPWORDS:
            seen.add(t)
            out.append(t)
    return out[:limit]


def _tri_terms(terms: list[str]) -> list[str]:
    """Trigram needs >= 3 characters; long words are cut by two so inflected forms (Russian endings) still match."""
    out = []
    for t in terms:
        if len(t) < 3:
            continue
        out.append(t if len(t) <= 5 else t[:-2])
    return list(dict.fromkeys(out))


def _match(terms: list[str]) -> str | None:
    return " OR ".join(f'"{t}"' for t in terms) if terms else None


class ProfileIndex:
    """In-memory index of ONE profile's passages. Built only from rows with this profile_id; undecryptable rows are skipped."""

    def __init__(self, st, s, profile_id: str, model: str | None):
        self.profile_id, self.model = profile_id, model
        self.con = sqlite3.connect(":memory:", check_same_thread=False)
        self.con.execute("create virtual table u using fts5(t, pj unindexed, tokenize='porter unicode61 remove_diacritics 2')")
        self.con.execute("create virtual table g using fts5(t, pj unindexed, tokenize='trigram')")
        self.lock = threading.Lock()
        self.meta: dict[int, dict] = {}
        self.bad = 0
        self.unembedded = 0
        ids: list[int] = []
        vecs: list[np.ndarray] = []
        pjs: list[str] = []
        dims = 0
        rows = s.execute(select(WorkChunk, WorkSource.title).join(WorkSource, WorkSource.id == WorkChunk.source_id)
                         .where(WorkChunk.profile_id == profile_id, WorkSource.profile_id == profile_id)
                         .order_by(WorkChunk.id)).all()
        for ch, title in rows:
            try:
                text = dec_profile(st, profile_id, ch.text_enc)
                loc = dec_profile(st, profile_id, ch.loc_enc) if ch.loc_enc else ""
            except Exception:
                self.bad += 1          # wrong key / forged row: never indexed, never returned
                continue
            pj = ch.project_id or ""
            body = "\n".join(x for x in (title, loc, text) if x)
            self.con.execute("insert into u(rowid, t, pj) values (?,?,?)", (ch.id, body, pj))
            self.con.execute("insert into g(rowid, t, pj) values (?,?,?)", (ch.id, body, pj))
            self.meta[ch.id] = {"source_id": ch.source_id, "project_id": ch.project_id, "n": ch.n, "tokens": ch.tokens,
                                "title": title, "loc": loc, "text": text, "words": frozenset(_terms(text, 64))}
            if model and ch.embedding_enc:
                try:
                    m, v = unseal_vec(st, profile_id, f"chunk:{ch.id}", ch.embedding_enc)
                except Exception:
                    self.bad += 1
                    continue
                if m == model and (not dims or len(v) == dims):
                    dims = len(v)
                    ids.append(ch.id)
                    vecs.append(v)
                    pjs.append(pj)
                    continue
            self.unembedded += 1
        self.vec_ids = np.array(ids, dtype=np.int64)
        self.vec_pj = np.array(pjs, dtype=object)
        self.mat = np.vstack(vecs).astype(np.float32) if vecs else np.zeros((0, 0), dtype=np.float32)
        self.vec_index = {cid: i for i, cid in enumerate(ids)}
        self.size_bytes = (sum(len(m["text"]) * 3 + 400 for m in self.meta.values()) + self.mat.nbytes)
        self.fingerprint: tuple | None = None
        self.last_used = time.monotonic()

    def lexical(self, table: str, match: str | None, projects: tuple[str, ...], k: int) -> list[int]:
        if not match:
            return []
        ph = ",".join("?" for _ in projects)
        with self.lock:
            cur = self.con.execute(f"select rowid from {table} where {table} match ? and pj in ({ph}) order by bm25({table}) limit ?",
                                   (match, *projects, k))
            return [r[0] for r in cur.fetchall()]

    def dense(self, qv: np.ndarray, projects: tuple[str, ...], k: int, floor: float) -> list[tuple[int, float]]:
        if not len(self.vec_ids) or self.mat.shape[1] != len(qv):
            return []
        sims = self.mat @ qv
        ok = np.isin(self.vec_pj, np.array(projects, dtype=object)) & (sims >= floor)
        idx = np.where(ok)[0]
        if not len(idx):
            return []
        top = idx[np.argsort(-sims[idx])[:k]]
        return [(int(self.vec_ids[i]), float(sims[i])) for i in top]

    def close(self) -> None:
        try:
            self.con.close()
        except Exception:
            pass


def _fingerprint(s, profile_id: str, model: str | None) -> tuple:
    n, mx, emb = s.execute(select(func.count(), func.coalesce(func.max(WorkChunk.id), 0), func.count(WorkChunk.embedding_enc))
                           .where(WorkChunk.profile_id == profile_id)).one()
    return (n, mx, emb, model)


class IndexCache:
    """Per-profile indexes, LRU, bounded by bytes (not by count). Never keyed by anything but one profile id."""

    def __init__(self, max_bytes: int = MAX_CACHE_BYTES):
        self.max_bytes = max_bytes
        self.items: OrderedDict[str, ProfileIndex] = OrderedDict()
        self.lock = threading.Lock()

    def get(self, st, s, profile_id: str, model: str | None) -> ProfileIndex:
        fp = _fingerprint(s, profile_id, model)
        with self.lock:
            idx = self.items.get(profile_id)
            if idx is not None and idx.fingerprint == fp:
                self.items.move_to_end(profile_id)
                idx.last_used = time.monotonic()
                return idx
            if idx is not None:
                self.items.pop(profile_id).close()
        idx = ProfileIndex(st, s, profile_id, model)
        idx.fingerprint = fp
        with self.lock:
            self.items[profile_id] = idx
            while len(self.items) > 1 and sum(i.size_bytes for i in self.items.values()) > self.max_bytes:
                _, old = self.items.popitem(last=False)
                old.close()
        return idx

    def invalidate(self, profile_id: str) -> None:
        with self.lock:
            idx = self.items.pop(profile_id, None)
        if idx:
            idx.close()

    def stats(self) -> dict:
        with self.lock:
            return {"profiles": len(self.items), "bytes": sum(i.size_bytes for i in self.items.values())}


def cache_for(st) -> IndexCache:
    c = st.__dict__.get("work2_index_cache")
    if c is None:
        c = st.__dict__["work2_index_cache"] = IndexCache()
    return c


def invalidate(st, profile_id: str) -> None:
    cache_for(st).invalidate(profile_id)


# ---------------------------------------------------------------------------------------------------------------------------
# Retrieval
# ---------------------------------------------------------------------------------------------------------------------------
def rrf(rankings: list[tuple[float, list[int]]], k: int = RRF_K) -> dict[int, float]:
    """Weighted reciprocal-rank fusion: sum of weight / (k + rank) over the lists an id appears in."""
    out: dict[int, float] = {}
    for w, ids in rankings:
        for r, i in enumerate(ids, 1):
            out[i] = out.get(i, 0.0) + w / (k + r)
    return out


def _jaccard(a: frozenset, b: frozenset) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def search(st, s, scope: ProfileScope, query: str, *, k: int = 8, use_embeddings: bool = True,
           embedding: tuple | None = None) -> SearchResult:
    """Hybrid retrieval for exactly (profile) or (profile + scope.project_id), plus the profile-wide knowledge of profiles that
    granted this one read access. Every index is one profile's; nothing else is ever looked at.

    embedding: the query's (cfg, vector, why) from query_embedding(), fetched before the transaction. Without it the query is
    embedded here, except inside a write transaction (`s` holds the write lock): then the search is lexical and says so,
    because nothing may wait on the network while every other writer waits."""
    notes: list[str] = []
    cfg, why = (None, "")
    qv: np.ndarray | None = None
    if embedding is not None:
        cfg, qv, why = embedding
    elif use_embeddings:
        from .journal import in_write_tx
        if in_write_tx(s):
            cfg, why = embed_settings(st, s)        # the same index (model) as other searches, but no query vector
            why = "Semantic search was skipped for this lookup; keyword search only." if cfg is not None else why
        else:
            cfg, why = embed_config(st, s)
            if cfg is not None:
                try:
                    qv = embed_svc.embed(st, cfg, [query[:2000]], query=True)[0]
                except embed_svc.EmbedUnavailable:
                    why = "The embedding service failed; keyword search only."
                    cfg = None
    if qv is None:
        notes.append(why or "Embeddings were not used; keyword search only.")
    terms = _terms(query)
    u_match, g_match = _match(terms), _match(_tri_terms(terms))
    parts: list[tuple[str, tuple[str, ...], bool]] = [(scope.profile_id, ("",) + ((scope.project_id,) if scope.project_id else ()), False)]
    parts += [(g, ("",), True) for g in scope.readable]
    rankings: list[tuple[float, list[int]]] = []
    owners: dict[int, tuple[ProfileIndex, bool]] = {}
    lex_ids: set[int] = set()
    dense_ids: set[int] = set()
    for pid, projects, granted in parts:
        idx = cache_for(st).get(st, s, pid, cfg.model if cfg is not None else None)
        if idx.bad:
            notes.append(f"{idx.bad} stored passage(s) could not be opened and were skipped.")
        if qv is not None and idx.unembedded:
            notes.append(f"{idx.unembedded} passage(s) are not embedded yet; they are found by keywords only.")
        lu = idx.lexical("u", u_match, projects, POOL)
        lg = idx.lexical("g", g_match, projects, POOL)
        rankings += [(W_LEX, lu), (W_TRI, lg)]
        lex_ids.update(lu)
        lex_ids.update(lg)
        found = set(lu) | set(lg)
        if qv is not None:
            d = idx.dense(qv, projects, POOL, cfg.min_score)
            rankings.append((W_DENSE, [i for i, _ in d]))
            dense_ids.update(i for i, _ in d)
            found |= {i for i, _ in d}
        owners.update({cid: (idx, granted) for cid in found})
    fused = rrf(rankings)
    if not fused:
        return SearchResult([], "hybrid" if qv is not None else "keyword", qv is not None, list(dict.fromkeys(notes)))
    ranked = sorted(fused, key=lambda i: -fused[i])[: max(k * 4, 12)]
    top = fused[ranked[0]]
    chosen: list[int] = []
    per_src: dict[str, int] = {}
    rest = list(ranked)
    while rest and len(chosen) < k:
        best, best_v = None, -1e9
        for c in rest:
            idx, _ = owners[c]
            m = idx.meta[c]
            if per_src.get(m["source_id"], 0) >= PER_SOURCE_CAP:
                continue
            sim = 0.0
            for o in chosen:
                oi, _ = owners[o]
                if oi is idx and c in idx.vec_index and o in idx.vec_index:
                    sim = max(sim, float(idx.mat[idx.vec_index[c]] @ idx.mat[idx.vec_index[o]]))
                else:
                    sim = max(sim, _jaccard(m["words"], oi.meta[o]["words"]))
            v = MMR_LAMBDA * (fused[c] / top) - (1 - MMR_LAMBDA) * sim
            if v > best_v:
                best, best_v = c, v
        if best is None:
            break
        chosen.append(best)
        rest.remove(best)
        per_src[owners[best][0].meta[best]["source_id"]] = per_src.get(owners[best][0].meta[best]["source_id"], 0) + 1
    hits: list[Hit] = []
    for cid in chosen:
        idx, granted = owners[cid]
        m = idx.meta[cid]
        mode = "hybrid" if (cid in lex_ids and cid in dense_ids) else ("semantic" if cid in dense_ids else "keyword")
        hits.append(Hit(cid, m["source_id"], m["title"], idx.profile_id, m["project_id"], m["n"], m["loc"], m["text"], m["tokens"],
                        round(fused[cid], 6), mode, granted))
    return SearchResult(hits, "hybrid" if qv is not None else "keyword", qv is not None, list(dict.fromkeys(notes)))


def audit_cross_read(s, scope: ProfileScope, result: SearchResult) -> None:
    """Record that passages of a granting profile were returned to another profile (needs a writer session)."""
    gh = [h for h in result.hits if h.granted]
    for g in sorted({h.profile_id for h in gh}):
        audit.record(s, scope.user_id, "work.profile.cross_read", g,
                     {"from_profile": scope.profile_id, "hits": sum(h.profile_id == g for h in gh)}, org_id=scope.org_id)
