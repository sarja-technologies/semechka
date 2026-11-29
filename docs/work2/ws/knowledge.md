# Workstream "knowledge": profiles, projects, knowledge, memory, context, storage

Branch `work2/knowledge` (cut from `feature/work-overhaul` 2caf90d). Scope: PLAN.md 4.1, 5.1 (profiles/projects/knowledge/memories/
decisions/findings/artifacts/conversations), 6, decisions 6 and 8, acceptance criteria 1 and 2. Investigation 06 and 07 section 4.

## What was built

| File | Content |
|---|---|
| `backend/semechka/work/storage.py` | `StorageProvider` protocol, `LocalStorage`, `get_storage(st)` |
| `backend/semechka/work/profiles.py` | `ProfileScope`, profiles, projects, memories, decisions, findings, artifacts, conversations, messages, purge, views |
| `backend/semechka/work/knowledge.py` | chunker, HTML extractor, ingest (`prepare` / `store`), per-profile FTS5 + vector index, `IndexCache`, hybrid `search` |
| `backend/semechka/work/context.py` | `Builder` (the `contracts.ContextBuilder`), `builder()`, `project_search` |
| `backend/semechka/work/memory.py` | `propose_after_run` |
| `backend/semechka/routers/work_v2_profiles.py` | `/api/work/v2/...` routes (38) behind `work2_gate` |
| `backend/tests/test_work2_profiles.py`, `test_work2_context.py` | 32 tests |

Edits to shared files (all inside `work2:knowledge` markers or one-line): `app.py` (import + `include_router`), `cli.py` (`BACKUP_DIRS`
now also lists `work2` and `work_artifacts`; the latter was missing from backups, investigation 07 1.4), `settings_reg.py` (four
`work2.*` limits), `work/models.py` (one column: `wp_chunks.loc_enc`, a table that exists nowhere yet, so no migration), `work/contracts.py`
(`ContextPack.notes: list[str] = []`, additive). No new tables, so `WORK2_TABLES` is unchanged.

## Storage provider (A)

`put(key, data) -> ref`, `get(ref)`, `delete(ref)`, `exists(ref)`, `stat(ref) -> BlobStat(size, mtime) | None`, `purge_scope("wp/<id>")`.
Keys are logical (`wp/<profile_id>/sources/<id>`, `wp/<profile_id>/artifacts/<id>`; kinds `wp`, `org`). The ref
(`wp/<profile_id>/<address>`) holds no path or provider name; address = HMAC(scope key, key + sha256(plaintext)) so `put` is idempotent
and two keys never share a blob (delete needs no reference counting). Files: `<data_dir>/work2/blobs/<kind>/<scope>/<aa>/<bb>/<address>`,
sealed with the vault purpose `wp:<profile_id>:blob` bound to the address (a blob copied under another profile cannot be opened:
tested). Atomic write (tmp, fsync, replace), mode 0600/0700.
Endo NAS: write a provider with the same six methods over the mount (same layout, plus a sentinel-file check so an unmounted mount never
writes to the root disk), copy blobs `get` then put-by-address, verify, switch `get_storage`. Nothing in the database changes.

## Profiles, scope, isolation (B)

* `for_user(st, s, principal, profile_id, project_id=None, *, include_archived=False) -> ProfileScope` and `for_user_id(st, s, user_id, ...)`
  raise `WorkError("not_found", 404)` for a missing profile, another person's profile, an inactive org membership, or a project of
  another profile. `ProfileScope(org_id, user_id, profile_id, project_id, readable)`; `readable` = profiles that granted this one read access.
* Content purposes: profile text (instructions, project brief, knowledge, memories, decisions, findings) `wp:<profile_id>:content`;
  vectors `wp:<profile_id>:vec`; conversations/messages `org:<org_id>:content`. Every query filters on `profile_id` before decrypting.
* `cross_profile_grants` on profile X lists profiles allowed to READ X's profile-wide knowledge (never memories, never project knowledge).
  Grantees must be the same person's other profiles (checked on write). Granted hits are flagged `granted`, labelled in the pack, and
  audited (`work.profile.cross_read`).
* Delete = archive; `?purge=1` removes rows (chunks, sources, memories, decisions, findings, artifacts, conversations, messages, pack
  log, wk_* run rows, wk_sources) and blobs, and drops the index. Purge is refused (409 `busy`) while a run of that profile/project is active.
  Projects behave the same. Nothing is seeded.
* Signatures used by the engine (exact):
  `create_conversation(st, s, principal, *, profile_id, project_id=None, title="") -> WorkConversation`;
  `get_conversation(st, s, principal, cid) -> WorkConversation`;
  `append_message(st, s, conv, *, role, text, run_id=None, citations=None, attachments=None, client_msg_id=None) -> WorkMessage` (a repeated
  `client_msg_id` returns the stored message);
  `list_messages(st, s, conv, limit=200) -> list[dict]`;
  `save_artifact(st, s, *, org_id, owner_user_id, profile_id, project_id, run_id, conversation_id, title, kind, mime, data, workspace_path=None) -> WorkArtifact2`;
  `add_finding(st, s, *, profile_id, project_id, run_id, claim, status, confidence, source_ids, notes="") -> WorkFinding`;
  `propose_memory(st, s, *, profile_id, project_id, scope, kind, text, provenance) -> WorkMemory`;
  `propose_decision(st, s, *, profile_id, project_id, title, decision, rationale="", provenance=None) -> WorkDecision`.
  Proposals are `proposed`; a duplicate (same normalised text or character-trigram cosine >= 0.9, any status) returns the existing row, so a
  rejected suggestion is never proposed again. Memories that look like secrets are refused.
  All services take the caller's session (writer where they write) and return ORM rows; `*_view` functions make the JSON.

## Knowledge and retrieval (C)

* Ingest: `knowledge.prepare(st, cfg, *, filename, data, title="", kind="file"|"note") -> Prepared` (no DB: extract via `files_svc.vet_upload` +
  `extract_svc` for txt/md/csv/json/pdf/docx/xlsx/pptx, a local `html.parser` extractor for HTML, token-aware chunking ~350 tokens, 15%
  overlap, heading path in the location, code fences kept whole, then embedding when `cfg` is given) and
  `knowledge.store(st, s, scope, prepared, *, project_id, created_by, source=None) -> WorkSource` (writes blob, source, chunks, sealed vectors;
  `source=` re-indexes in place). The router runs `prepare` in a thread, then takes the write lock. Duplicate content in the same scope is 409.
* Search: `knowledge.search(st, s, scope, query, *, k=8, use_embeddings=True) -> SearchResult(hits, mode, semantic, notes)`. Per profile an
  in-memory index: FTS5 `porter unicode61` + FTS5 `trigram` (long terms are cut by two characters so Russian word forms match), float32
  matrix (brute-force cosine, floor `embeddings.min_score`, vectors of another model ignored), weighted RRF (1.0 / 0.7 / 1.2, k=60), MMR
  (lambda 0.7), at most 3 passages per source. Scope is exactly (profile) or (profile + project) plus granted profiles' profile-wide knowledge.
  `semantic` is False and `notes` says why when embeddings were not used; `notes` also reports passages not embedded yet and rows that could
  not be decrypted (those are skipped, never returned).
* `IndexCache` is LRU by bytes (default 256 MB), one index per profile, validated by a (count, max id, embedded count, model) fingerprint on
  every get and dropped explicitly on any store/delete/purge.
* `context.Builder.build(s, st, *, user_id, profile_id, project_id, conversation_id, query, budget_tokens, run_id=None, agent_id=None) -> ContextPack`
  (`s` first, as in `contracts.ContextBuilder`; `s` must be a writer session). Order: identity, profile instructions, background, project brief +
  objectives, project instructions, active memories (pinned first, then creation order; relevance only decides which fit), active decisions,
  then knowledge (fenced untrusted, numbered `[n]`), findings (fenced), artifact titles. Shares of the budget: profile 18%, project 14%,
  memory 12%, decision 8%, knowledge 36% (+ whatever the stable parts leave), findings 8%, artifacts 4%; minimum budget 400 tokens; the
  person's long text is truncated with `[truncated]`. Short follow-ups (<= 6 words) borrow the last two user messages of the conversation.
  Every build writes one `wp_pack_log` row (kind, ref, tokens; no text). `pack.notes` carries the honest flags.

## Memory proposals (D)

`memory.propose_after_run(st, run_id, *, client=None, model_id=None) -> {"memories": [ids], "decisions": [ids], "skipped"?: reason}` (async).
Client = argument or `st.__dict__["work2_model_client"]` (a `ModelClient`); model = argument, else `profile.model_prefs["helper"]`, else
`["subagent"]`, else `["orchestrator"]`, else `st.work2_helper_model`. Reads only the last 6 user messages of the conversation and the run's final
assistant message (or `wk_runs.result_enc`); never tool, web or file text. At most 5 proposals, stored as proposed with provenance
(`run_id, conversation_id, message_id, model, by="agent"`); decisions only when the run has a project. `profile.tool_prefs["memory_extract"] = false`
turns it off. Without a client or model it returns `skipped` and does nothing. A model failure never raises.

## API (E)

All under `/api/work/v2`, gate = `work2_gate`, anonymous gets 401, other people's objects 404, every mutation audited (`work.<thing>.<verb>`):
profiles (list `?archived=1`, create, get, patch, delete `?purge=1`), `profiles/{pid}/knowledge` GET/POST (multipart `file` [+`title`] or JSON
`{title, text}`), `projects/{prj}/knowledge` GET/POST, `DELETE /knowledge/{sid}`, `POST /knowledge/{sid}/reindex` (not in PLAN: re-chunk and
re-embed, for after the embedding service returns), `profiles/{pid}/memories` GET/POST, `PATCH|DELETE /memories/{mid}`, `profiles/{pid}/projects`
GET/POST, `projects/{prj}` GET/PATCH/DELETE, `projects/{prj}/search?q=`, `projects/{prj}/decisions` GET/POST, `PATCH|DELETE /decisions/{id}`,
`projects/{prj}/findings`, `/artifacts`, `/sources` (read-only list of `wk_sources`), `artifacts/{aid}` + `/content` + `/preview` + DELETE,
conversations list/create/get/patch/delete and `conversations/{cid}/messages` GET.
Artifact download is always `attachment` with `sandbox` CSP. Preview: HTML under `sandbox; default-src 'none'` (no script); with
`?interactive=1` AND `kind == "html"`: `sandbox allow-scripts` (never `allow-same-origin`), `connect-src 'none'`. `X-Frame-Options: SAMEORIGIN` is set so the SPA can
frame it. The SPA iframe must also carry `sandbox="allow-scripts"` (no `allow-same-origin`). Non-previewable types answer 415.
Not here (engine's): `POST /conversations/{cid}/messages`, `/projects/{prj}/runs`, runs, events.

## How to test

```
rsync -a --delete --exclude .git --exclude node_modules --exclude web/build ./ aurora:/mnt/storage/semechka-work-dev/knowledge/
ssh aurora 'cd /mnt/storage/semechka-work-dev/knowledge/backend && PYTHONPATH=. nice -n 10 ~/work/semechka-h3refs/.venv/bin/python -m pytest -q tests/test_work2_profiles.py tests/test_work2_context.py'
```
Evidence (Aurora, Python 3.14, SQLite 3.46.1, 2026-11-30): `test_work2_profiles.py` + `test_work2_context.py`: 32 passed in 31 s. Related existing
tests: `test_security_hardening, test_backup, test_migrations, test_permissions, test_privacy_hygiene, test_knowledge`: 87 passed, 1 failed
(`test_every_non_public_route_rejects_anonymous_callers` fails on `GET /api/media/assets/{aid}/download` -> 422; I ran the same test on the
base commit 2caf90d and it fails identically, so it predates this work; none of the `/api/work/v2` routes is in the failure list);
`test_settings_audit_ops, test_files_contexts, test_semantic`: 41 passed. Doubles: the embedding endpoint (`tests/fake_embed.py`) and a scripted `ModelClient`.

## Known limitations (honest)

* Retrieval quality was measured only on a tiny EN+RU corpus with lexical/trigram search, and on the fake embedder (it tests plumbing). The real
  Qwen3 embedding model, the router and the Spark were NOT exercised. The 0.47 floor is the existing global setting (`embeddings.min_score`).
* The index is rebuilt wholesale after any change to a profile (not incremental) and holds the profile's plaintext passages in RAM (cap 256 MB
  across profiles, always keeps at least the profile in use). Fine for thousands of passages, untested at 50k.
* Ingestion is synchronous inside the upload request (limit 25 MB, 50,000 passages per profile, settings `work2.knowledge.*`); it does not use
  `jobs_svc`. A huge PDF blocks that request while it is extracted. No OCR; images are refused.
* `wp_memories.embedding_enc` and `wp_chunks`' `embedding_enc` for memories are unused: memory dedup and ranking use character-trigram cosine
  (lexical), not neural embeddings.
* Cross-profile grants: same owner only, profile-wide knowledge only, read only.
* `build()` may call the embedding service once while the caller's writer session is open; call it from a thread. The audit row for granted hits is
  written on the caller's session.
* Memory proposals read the final answer, which can repeat web text; they are only ever proposals and carry provenance, and the person reviews them.
* Artifacts have no versions; only the engine creates them (no user upload route). No profile export/import, no pack-preview endpoint.
* Production runs Python 3.12 and SQLite 3.45.1 (FTS5 and trigram confirmed there by investigation 06); tests ran on 3.14 / 3.46.

## Integration notes

* Engine: `from semechka.work.context import builder`; `builder().build(s, st, ...)` per agent start; pass the server-side `ToolCtx` ids, never model-supplied ones.
  Call `profiles.append_message` for the user message and the final answer (with `run_id`), then `await memory.propose_after_run(st, run_id)` after a run
  succeeds. Tools for knowledge search / memory proposals should call `knowledge.search` with `profiles.for_user_id(st, s, ctx.user_id, ctx.profile_id, ctx.project_id)`.
* Models: install the real client as `st.__dict__["work2_model_client"]`; `model_prefs["helper"]` is a new optional key read only by `memory.py`.
* Research: store extracted text with `get_storage(st).put("wp/<profile_id>/research/<name>", data)` and keep the ref in `WkSource.text_ref`;
  findings should reference `WkSource.id` values in `source_ids`. Purge deletes `wk_sources` rows of the profile/project and the whole `wp/<profile_id>` blob tree.
* Web: use the JSON shapes of the `*_view` functions; knowledge uploads return `{..., "notes": [...]}` (e.g. "Not embedded yet"); show `notes`.
* Rollback: the new tables stay unversioned; `downgrade()` drops them. Export profile content first if any real data exists.
