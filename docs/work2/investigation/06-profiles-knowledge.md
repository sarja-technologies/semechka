# 06 - Work Profiles, Projects, memory and context retrieval: what exists and how to build on it

Worktree: `/home/dembele/Documents/GitHub/semechka-work2` (branch `feature/work-overhaul`, HEAD 09913e1, `backend/pyproject.toml` version 0.21.0).
Paths below are relative to `backend/semechka/` unless they start with `web/`, `docs/` or `tests`. Investigation was read-only. Production facts
were read from the Spark Salted database with a read-only SQLite URI (counts and non-secret setting keys only; no conversation content).

---------------------------------------------------------------------------------------------------------------------------------

## 1. Executive summary

* There is NO "Work Profile", "Project", or "decision log" concept anywhere. The pieces that exist are (a) a personal/team **knowledge
  stack** (`kn_*`, keyword only, used by Chat), (b) an org/workspace **files + contexts + hybrid retrieval stack** (`ws_*`, `contexts`,
  `ws_chunks`, used by cloud agents), (c) per-agent **memory** (`agent_memory`), (d) **assistants** (saved system prompt + model + params +
  collections, Chat only), (e) **Work sessions** (two generations: legacy `work_sessions` and Goose `work_goose_sessions`) that carry no
  identity, knowledge or memory between sessions except per-session notes and skills.
* Two parallel retrieval stacks exist and do not share code paths: Chat uses the keyword-only legacy stack; agents use the hybrid
  (BM25 + dense, RRF) stack. The hybrid stack is the right base for the overhaul. Its pieces (extraction, chunking, jobs, embedding with
  long-input recovery, in-memory FTS5 index with per-key cache, RRF fusion, prompt framing) are reusable as functions; the tenancy
  coupling (Workspace/ACL/`Authz`) is what makes the whole stack hard to reuse unchanged for personal Work Profiles.
* **SQLite FTS5 is available** on the Spark Salted venv (SQLite 3.45.1, `ENABLE_FTS5`, plus `trigram` tokenizer and `ENABLE_LOAD_EXTENSION`).
  The existing code already uses FTS5 (porter + unicode61) but only in an in-memory database rebuilt from decrypted chunks, because all
  content is encrypted at rest. That privacy design is the main constraint for the new design.
* Production is greenfield for this area: Salted DB (schema version 13) has 0 workspaces, 0 files, 0 chunks, 0 contexts, 0 agents, 0 agent_memory,
  0 work_sessions, 0 kn_collections, 0 assistants. Only `work_skills` (7 rows) and 142 conversations / 499 messages exist. No data migration burden.
* Embeddings are configured on Salted: `embeddings.url = http://127.0.0.1:8080` (the llama.cpp router), `embeddings.model = qwen3-embedding-0.6b`
  (router preset: ctx 8192, parallel 2, so 4096 tokens per input slot, pooling last, Q8_0). `modes.work.enabled`, `modes.knowledge.enabled`,
  `modes.agents.enabled` are true; `cloud.workspaces.enabled` has no row (defaults off).
* Recommended shape: new additive `wp_*` tables (no schema-version bump, registered in `UNVERSIONED_TABLES`), content encrypted with a
  **per-profile** vault purpose (cryptographic isolation on top of SQL filtering), reuse `extract_svc`, `embed_svc`, `jobs_svc`, `MemIndex/IndexCache`,
  refactor the RRF code in `contexts_svc.retrieve` into a shared module, keep the in-memory FTS5 index but make it incremental and add a
  second tokenizer for non-English text.

---------------------------------------------------------------------------------------------------------------------------------

## 2. What exists today

### 2.1 Identity, tenancy and encryption (the substrate)

| Thing | Where | Facts |
|---|---|---|
| Users, roles, teams | `models.py` (`User` l.21, `Role` l.41, `Team` l.59, `TeamMember`) | Platform principal: `ctx.principal` with `.can(perm)`, `.team_ids`. |
| Org tenancy | `models_tenancy.py` (122 lines): `Org`, `OrgRole`, `OrgMember`, `Group`, `GroupMember`, `Workspace`, `WorkspaceMember`, `AclEntry` | `Workspace` has `parent_id`, `inherit_members`, `visibility` (private/shared), `policy` JSON, `quotas`. No owner or kind column. |
| Authorisation | `authz.py` (`Authz` l.168, `check` l.268, `require` l.361, `visible_workspaces` l.368, `intersect`) | Deny-wins; content perms are "sensitive" and never covered by wildcard grants. Perm registry already has `mem.read`, `mem.write`, `ctx.read/write/manage`, `file.*`, `agent.*`. Workspaces whose `policy["system"]` is truthy are never listed (l.375): the precedent for hidden internal workspaces (used by `work_svc.ensure_agent`, l.166). |
| Encryption | `crypto.py` `Vault` (l.40): AES-GCM, key = HKDF(master key, info = `semechka/<purpose>`), purpose string bound as AAD; `encrypt/decrypt` (str) and `encrypt_bytes/decrypt_bytes(data, purpose, bind)` | Org content uses purpose `org:<org_id>:content`, vectors `org:<org_id>:vec` bound to chunk id. There is ONE master key per instance (`data/master.key`); "per-org key" is a derived key. Any purpose string can be used, so a per-profile purpose is free. |
| Durable jobs | `jobs_svc.py` + `models_files.Job` (l.~105): `enqueue(s, kind, org_id, ws_id, user_id, payload, priority)`, `@handler(kind)`, lease 300 s, `MAX_ATTEMPTS=3`, `CONCURRENCY = {"ingest": 2, "embed": 1, "agent": 2}` (l.25), re-authorisation at start (`still_authorised`) | Handlers receive ids only. Already survives restart. |
| Audit | `audit.record(s, user_id, action, target, detail, ip, org_id=)` | Used everywhere; reuse for every profile/memory mutation. |

Salted prod: 1 org, 10 org_members, 10 users. All real users are in the single default org (auto_join).

### 2.2 Legacy knowledge stack (Chat): `models_knowledge.py`, `knowledge_svc.py`, `chat_context.py`, `routers/knowledge.py`, `routers/assistants.py`

Tables (`models_knowledge.py`, all text Vault-encrypted with purposes `kn.name`, `kn.chunk`, `as.name`, `as.prompt`):

* `kn_collections(id k_, owner_id, team_id NULL, name_enc, description_enc, version, created_at, updated_at)`: personal if `team_id` NULL else team-readable.
* `kn_documents(id d_, collection_id, uploader_id, filename_enc, kind text|pdf, size_bytes, n_chars, n_chunks, created_at)`.
* `kn_chunks(id int, doc_id, collection_id, ord, text_enc)`.
* `assistants(id a_, owner_id, visibility private|team|org, team_id, name_enc, description_enc, prompt_enc, model_id, params JSON, collection_ids JSON, ...)`.
  **This is the closest existing thing to "profile instructions"**: saved system prompt (<= 8000 chars) + default model + sampling params + attached
  collections. Explicitly "no tools" (docstring l.1 of `routers/assistants.py`). No memory, no projects, no permission policy.
* `conversation_contexts(conversation_id PK, assistant_id, collection_ids JSON)`: how a conversation points at an assistant/collections.
* `message_sources(message_id PK, sources_enc)`: citations shown for one reply.

Retrieval (`knowledge_svc.py`):
* Extraction `extract_text` (l.~50): text/code extensions allow-list (`TEXT_EXT`), PDF via pypdf with text layer; binary, non-UTF-8 and scans rejected with an honest message. No docx/xlsx/pptx here.
* Chunking `chunk_text` (l.95): paragraph-aware, `CHUNK_CHARS = 1200`, `OVERLAP = 150` characters; long paragraphs split on whitespace.
* Index: `MemIndex` (l.144) = in-memory SQLite `fts5(text, tokenize='porter unicode61 remove_diacritics 2')`, one rowid per chunk; `fts_query` (l.133) builds `"t1" OR "t2" ...` from <= 32 distinct non-stopword terms (English + Russian stopword list, l.~34-42); `bm25()` ranking. `IndexCache` (l.166): LRU of `CACHE_ENTRIES = 8` indexes, idle expiry `CACHE_IDLE_SECONDS = 600`, key = sorted `(collection_id, version)` tuples, purged on `touch()`.
* `search()` (l.~230) decrypts ALL chunks of the visible collections to build the index on a cache miss. `build_context()` packs hits by **characters** (`knowledge.context_chars` default 6000, `knowledge.top_k` default 5) with numbered `[n]` markers and an untrusted-data framing.
* Chat glue `chat_context.py`: `resolve()` (l.72) builds system parts from workspace prompt, assistant prompt, collections (re-checked against *current* permissions each generation); `retrieve(ctx, r, query)` (l.101) uses the **raw latest user message** as the query; keyword only.
* UI: `web/src/routes/(app)/knowledge/+page.svelte` (183 lines), `+agents/+page.svelte` (118 lines, it is the assistants editor), `web/src/lib/components/ContextBar.svelte` (64 lines: assistant + collection picker in the composer), `Sources.svelte`.
* API: `routers/knowledge.py` GET/POST `/api/knowledge/collections`, PATCH/DELETE, `/documents`, POST `/collections/{cid}/search`, GET `/info` (states honestly "keyword (BM25)... English word forms are stemmed; other languages match exact words"). Limits (settings_reg.py l.695-711): 20 collections/person, 200 docs/collection, 2048 KB/doc, 20000 passages/collection, top_k 5, context_chars 6000.

### 2.3 Workspace files + contexts + hybrid retrieval stack: `models_files.py`, `files_svc.py`, `extract_svc.py`, `ingest_svc.py`, `embed_svc.py`, `contexts_svc.py`, `routers/files.py`

Tables (`models_files.py`, created by migration 9 `_TABLES_9`):
* `ws_folders`, `ws_files(id fi_, org_id, workspace_id, folder_id, name (clear), mime, kind, size, current, restricted, tags JSON, created_by, deleted_at...)`, `ws_file_versions(id fv_, file_id, n, size, sha256, source upload|edit|restore|agent|import, job_id, ...)` (bodies on disk, encrypted `org:<id>:files`, `FileStore` in `files_svc.py` l.88), `ws_file_access` (read/download/preview/retrieve log with `via`), `ws_doc_text(version_id PK, status pending|ok|unsupported|failed, extractor, n_chars, text_enc, meta, index_version)`, `ws_chunks(id int, org_id, workspace_id, file_id, version_id, ord, loc "p. 3" / "sheet X", text_enc, embedding BLOB NULL, embed_model)`, `jobs`, `contexts(id cx_, org_id, workspace_id (home), name, description, restricted, version, archived)`, `context_items(context_id, file_id, pinned_version)`, `context_attachments`, `context_versions` (snapshots).
* `extract_svc.py` (229 lines): `extract(name, kind, data) -> Extracted(segments[(loc,text)], extractor, meta)`; extractors for txt, csv, json, pdf (`p. N` segments), docx, xlsx (sheet segments of 25 rows), pptx. ZIP-bomb guards (`check_zip`: 5000 entries, 300 MB, ratio 150). `MAX_TEXT_CHARS = 5_000_000`. No OCR, no HTML, no images/audio/video ("Unsupported" with honest reason).
* `ingest_svc.py` `@handler("ingest")` (l.64): re-checks `file.write`, extracts, writes `DocText`, deletes old `Chunk` rows, **re-uses the legacy `knowledge_svc.chunk_text` (1200/150 chars)** per segment, enqueues an `embed` job when an embedding service is configured, bumps context versions. `INDEX_VERSION = 1` and `reindex()` for re-chunking migrations.
* `embed_svc.py` (474 lines): config from settings `embeddings.url/model/query_instruction/min_score(0.47)`; router API key looked up from the `llamacpp` backend row (`_router_key` l.~49); `embed(st, cfg, texts, query=)` batches of 16, `MAX_CHARS = 6000`, **long-input recovery** (per-item retry, `/props` slot limit, `/tokenize`, windowed mean-pool, `MAX_PIECES = 8`), unit-normalised float32, `EmbedUnavailable` never returns partial output. `seal/unseal` (l.411/415): vector bytes AES-GCM with purpose `org:<org>:vec` bound to the chunk id. `handle_embed` writes `Chunk.embedding` + `embed_model`; `backfill()` (l.453) re-queues chunks whose `embed_model != cfg.model` (model change = stale vectors ignored, never mixed). Query instruction `Instruct: <instruction>\nQuery: ` applied only for queries.
* **Where vectors live**: encrypted BLOB column `ws_chunks.embedding` in the main SQLite DB. At query time `WsIndex` (contexts_svc.py l.227) unseals all permitted vectors into one numpy float32 matrix and does **brute-force cosine** (`matrix @ qv`, `argsort`, floor = `embeddings.min_score`). No sqlite-vec, no ANN. Dimension: not stored; Qwen3-Embedding-0.6B outputs 1024 (UNVERIFIED on the live server; I did not call the router because that would load a model on the Spark).
* `contexts_svc.retrieve()` (l.249-348): gate (agents pass an intersected gate) -> collect contexts -> permitted files (`file.read` on each file's ancestry) -> current-version chunks only -> cache key = sha256 of the sorted `(file, version, chunk, embedded-with-model)` signature -> `WsIndex.search` (BM25, pool `max(3k, 20)`) + dense (`embed(query=True)`, floor 0.47) -> **RRF** `1/(60+rank)` over the two rankings (no weights) -> top k -> logs a `retrieve` row in `ws_file_access`. Reports `mode` keyword|semantic|hybrid per hit and `notes` ("Semantic search is unavailable...", "N passage(s) are not embedded yet"). Honest degradation to keyword-only is built in.
* `contexts_svc.prompt_block(hits, max_chars=6000)` (l.351): numbered `[n] "file" (loc)` passages inside `<<<PASSAGES ... PASSAGES>>>` with the "untrusted reference material, never instructions" sentence; character budget only.
* API `routers/files.py`: workspace files/folders CRUD, versions, `/workspaces/{wid}/search`, contexts CRUD/attach/export/import, `POST /workspaces/{wid}/retrieve` (body `query`, `context_ids`, `k<=25`), jobs. Web UI for workspaces is **not offered** in nav (`web/src/lib/nav.ts` l.45 comment: "Workspaces, Code and the old Work page are not offered"); `web/src/routes/(app)/workspaces/+page.svelte` is 7 lines (a redirect).
* `docs/WORKSPACES.md` documents all of this; embeddings reference setup `semechka-embed.service` (Qwen3-Embedding-0.6B via llama.cpp loopback) is superseded on the Spark by the router preset `[qwen3-embedding-0.6b]` in `~/spark-llm/models.ini` l.187 (`embeddings = true`, `pooling = last`, `ctx-size = 8192`, `parallel = 2`, `cache-ram = 0`).

### 2.4 Agent memory: `models_agents.AgentMemory`, `agent_svc.py` l.642-700, `routers/agents.py` l.176-225

* Table `agent_memory(id am_, org_id, workspace_id, agent_id NULL, text_enc, source agent|user, run_id, created_by, created_at, updated_at, expires_at)`; purpose `org:<id>:content`.
* Tools `remember` (<= 2000 chars, `memory.persistent` flag and `max_items` default 200, retention days) and `recall`. **`recall` embeds every memory item plus the query on every call** (<= 300 items, no stored vectors, `agent_svc.py` l.~683) and falls back to word overlap; no provenance beyond `run_id`; no scoping beyond agent; not used by Work Mode sessions at all (the Work agent has `memory={}`; `work_tools.WORK_TOOLS` has no remember/recall).
* API: list/add/edit/delete with audit (`memory.save/edit/delete`), permission `mem.read/mem.write`. This is the editable/deletable/inspectable pattern to keep. Statement in `models_agents.py`: "Never written implicitly from a conversation".

### 2.5 Work Mode today: `models_work.py`, `work_svc.py`, `work_prompt.py`, `models_goose.py`, `goose_svc.py`, `work_skills.py`

* Legacy (0.6/0.7): `work_sessions` (user_id, org_id, title, objective_enc, `state_enc`, model_id, agent_id = hidden per-org Work agent, container/volume, network, autonomy, `skill_ids`, limits), `work_messages`, `work_events`, `work_artifacts(session_id, path, name, mime, size, sha256, stored_asset, saved_to_library)`, `work_skills(scope org|user, name, title, description, category, body_enc <= 64 KB, files_enc <= 1 MB, enabled)`.
* Goose (current UI path, 0.21.0): `work_goose_sessions(conversation_id UNIQUE, user_id, org_id, goose_session_id, model, autonomy ask|smart|auto, mcp JSON, skills JSON, title_enc, container, current_turn_id, ...)` + `work_goose_events`. Skills are written into the container at `.home/.agents/skills/<name>/SKILL.md` (`goose_svc.py` l.536-565). Created by `create_all` only (migration 11's `_down_11` drops them; not in `UNVERSIONED_TABLES`).
* "Memory" of a Work session = `state_enc` JSON `{notes[<=12], files[<=25], results[<=6], last_answer}` rendered into a `STATE_BLOCK_CHARS = 3000` block (`work_svc.py` l.473-520) via the `work_note` tool; plus `work_prompt.history()` (l.69): last 40 messages within `HISTORY_CHARS = 24_000` and 4000 per item, tool detail NOT replayed; context fitting `context_budget_chars()` (l.163; `UNKNOWN_CTX = 16384` tokens, `MAX_TOKENS_RESERVE = 4096`, `CODE_RATIO = 0.4`). When too long, oldest results/notes/files are dropped. No summarisation.
* Skills are the only reusable cross-session knowledge in Work today (7 rows in prod). They are reference text the model reads on demand (`read_skill`); good model for "instruction files", not for memory.
* The Work page `web/src/routes/(app)/work/+page.svelte` just redirects to `/chat?mode=work`; Work is a Chat|Work toggle inside `ChatView.svelte` (l.31-45, 164-170) rendering `components/workmode/WorkPane.svelte`; client `web/src/lib/workmode/client.ts` (78 lines). The Work session is bound to ONE conversation (`conversation_id` unique) and has no profile/project field. Work never calls `knowledge_svc`/`contexts_svc`.

### 2.6 Chat context building (`chat_svc.py`)

* `build_messages()` (l.149): linear path of the conversation tree -> messages; attachments inlined (`_file_block`) or sent as images (max 4 resent, `VISION_IMAGES_MAX`).
* `fit(messages, n_ctx, max_tokens, ratio)` (l.267): drops the OLDEST messages until `estimate()` <= `n_ctx - min(max_tokens, n_ctx/4) - 64`; keeps system message and newest; **no summarisation, no memory of what was dropped**. Token estimate = chars * ratio (default `DEFAULT_RATIO = 0.3`, learned from engine refusals via `learn()` l.~250 and `CTX_ERR`), `IMAGE_TOKENS = 1100`.
* `window_for(st, model)` (l.259): `m.defaults["ctx"]` (admin) else learned `n_ctx` else `m.meta["slot_ctx"]` (router per-slot window).
* Prompt override (`prompt_override.py`, 449 lines) and `presets.py` (43 lines) are NOT relevant to this work: the first parses video generation settings out of prompts, the second is deployment presets (personal/business/managed). Neither contains profile/instruction concepts.

### 2.7 Quality limits of retrieval today (measured by reading the code; no benchmark was run, per the no-test rule)

1. Two stacks, duplicated: Chat retrieval is keyword-only (legacy), agent retrieval is hybrid. Anything built on Chat's gets no semantic ranking.
2. Query = raw last user message (`chat_context.retrieve`), no history awareness, no rewriting ("what about the second one?" retrieves nothing).
3. Language: porter stemmer is English-only; Russian (and any non-English) matches exact word forms only (`routers/knowledge.py` /info says so). The user writes Russian. Stopword list covers en+ru. No `trigram` or Russian stemmer in use; `snowballstemmer`/PyStemmer are not in the Salted venv (pip list showed numpy 2.5.4, pypdf 6.21.2, python-docx 1.2.0, openpyxl 3.1.5, httpx 0.28.1, SQLAlchemy 2.1.6).
4. BM25 over an OR query of all terms, no phrase/proximity, no field weighting (no filename/heading boost).
5. Chunking: char-based 1200/150, paragraph-aware only; no heading path, no token counting, tables become plain text; a chunk has no title context ("which document/section") in its embedding text.
6. Dense retrieval: single threshold 0.47 calibrated on one model; RRF has no weights; no reranker; no MMR/diversity; pool `max(3k, 20)`; no neighbour-chunk expansion.
7. Index lifecycle: cache miss = decrypt every permitted chunk + unseal every vector (O(N)); any change to the permitted set changes the signature and rebuilds the whole index; `CACHE_ENTRIES = 8` global across all users and scopes. Fine for 10 users and thousands of chunks; not fine for large project knowledge bases with frequent writes.
8. Memory recall embeds all items each call (no stored vectors), is agent-scoped only, and is not wired into Work.
9. Context packing is in characters, not tokens, uses a flat `max_chars` and a single section; no budget allocation across instructions, memory, knowledge, findings and history.
10. No OCR, no URL/web-page ingestion, no audio transcripts, no image captions, no HTML extractor in `extract_svc`.
11. Embedding service is the shared Spark router (`:8080`): an embed request can trigger a model load/evict on a memory-managed GB10; `parallel = 2` gives 4096 tokens per slot (hence the long-input recovery code).
12. Provenance of retrieved passages is good (file, version, loc, via-context) but only for files; there is no provenance model for memories/findings/web sources.

---------------------------------------------------------------------------------------------------------------------------------

## 3. Design

### 3.1 Principles

1. **Profile is the isolation boundary, project is the working scope.** Every row carries `profile_id`; project-scoped rows also carry `project_id`. Retrieval always receives a `Scope` object produced by a single function after an ownership check; no retrieval function accepts raw ids from a request.
2. **Cryptographic isolation as a second line.** Encrypt every content column with vault purpose `wp:<profile_id>:content` (and vectors with `wp:<profile_id>:vec`, bound to the row id). A bug that selects another profile's rows then fails AES-GCM authentication instead of leaking text. Cost: none (HKDF derives on first use, `crypto.py` l.45). Deleting a profile deletes rows; this does not need key shredding.
3. **Reuse functions, not the tenancy tree.** Personal profiles must not require creating a `Workspace` + roles + ACL per profile. Keep `Authz` for org/team-shared profiles later through a nullable `workspace_id` bridge (see 3.9).
4. **Honest and editable.** Every memory/decision/finding is visible, editable, deletable, with provenance and an audit event, exactly like `agent_memory` today. Nothing is learned silently; auto-extraction creates `proposed` rows by default.
5. **Additive schema, no version bump.** Pure new tables go through `create_all` and are listed in `migrations.UNVERSIONED_TABLES` (precedent: `studio_projects`, `api_tokens`, `agent_job_records`, l.779), so Salted/Roasted/Staging and a rollback to 0.21.0 keep working (an older program ignores unknown tables).
6. **Retrieval is token-budgeted and degrades visibly** (keyword-only when embeddings are down, with a note, as `contexts_svc` already does).

### 3.2 Ownership and sharing model

* `wp_profiles.owner_id` (user) and `org_id` (the user's active org membership at creation; Salted has one org). `visibility`: `private` (default) | `org` (read-only share of instructions and knowledge to org members, never memory) in a later phase. Team sharing reuses `Team` (as assistants do).
* Profile membership beyond the owner is a deliberate non-goal for phase one. Authorisation = `profile.owner_id == user.id and user active and org membership active` plus platform mode gate (`mode.work`, `modes.work.enabled`). Any Work permission policy (Ask / Automatic / Full Workspace Access) is stored on the profile and project but enforced by the execution layer (another investigator's area); the profile only stores the *default* and a *ceiling*.
* Admin ceilings stay in settings (`work.*`), never overridden by profile content (principle already in `docs/WORK_MODE.md` section 1.6: "Permissions are never widened by content").

### 3.3 Tables (SQLAlchemy models in a new `models_profiles.py`; DDL shown as SQLite for clarity)

All ids use `uid(prefix)` from `models.py`. Text columns holding user content are `*_enc` (Vault). Clear-text columns are administrative metadata only (names are encrypted in `kn_*` and clear in `ws_*`; for profiles use encrypted `name_enc` to match the personal knowledge stack, plus a clear short `slug`-free ordering key if needed).

```sql
-- 1. Profiles: a persistent identity
CREATE TABLE wp_profiles (
  id            TEXT PRIMARY KEY,                 -- wpf_...
  owner_id      TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  org_id        TEXT NOT NULL,
  name_enc      TEXT NOT NULL,                    -- purpose wp:<id>:content
  description_enc TEXT NOT NULL DEFAULT '',
  instructions_enc TEXT NOT NULL DEFAULT '',      -- system instructions, <= 16000 chars
  model_prefs   JSON NOT NULL DEFAULT '{}',       -- {"planner": model_id|null, "worker": ..., "helper": ..., "min_ctx": 32768, "require": ["tools","structured"]} ids only
  permission    JSON NOT NULL DEFAULT '{}',       -- {"mode": "ask|auto|full", "ceiling": "ask|auto|full", "network": false, "tools_allow": [...], "tools_deny": [...]}
  memory_policy JSON NOT NULL DEFAULT '{}',       -- {"extract": "off|propose|auto", "retention_days": null, "max_items": 2000, "scopes": ["profile","project"]}
  skill_ids     JSON NOT NULL DEFAULT '[]',       -- work_skills ids attached by default
  visibility    TEXT NOT NULL DEFAULT 'private',  -- private | org (later)
  workspace_id  TEXT,                              -- optional bridge to a tenancy Workspace (3.9)
  version       INTEGER NOT NULL DEFAULT 1,        -- bumped on content change = cache key
  archived      INTEGER NOT NULL DEFAULT 0,
  created_at REAL, updated_at REAL
);
CREATE INDEX ix_wp_profiles_owner ON wp_profiles(owner_id, archived);

-- 2. Projects inside a profile
CREATE TABLE wp_projects (
  id TEXT PRIMARY KEY,                             -- wpj_...
  profile_id TEXT NOT NULL REFERENCES wp_profiles(id) ON DELETE CASCADE,
  name_enc TEXT NOT NULL,
  brief_enc TEXT NOT NULL DEFAULT '',              -- goal, constraints, definition of done
  instructions_enc TEXT NOT NULL DEFAULT '',       -- project-level additions; appended after profile instructions, never replacing them
  model_prefs JSON NOT NULL DEFAULT '{}', permission JSON NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'active',           -- active | paused | done | archived
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL, updated_at REAL
);
CREATE INDEX ix_wp_projects_profile ON wp_projects(profile_id, status);

-- 3. Link existing conversations / Work sessions to a profile/project (no ALTER on existing tables)
CREATE TABLE wp_links (
  conversation_id TEXT PRIMARY KEY,                -- conversations.id (no FK on purpose, same as work_goose_sessions)
  profile_id TEXT NOT NULL REFERENCES wp_profiles(id) ON DELETE CASCADE,
  project_id TEXT REFERENCES wp_projects(id) ON DELETE SET NULL,
  created_at REAL
);
CREATE INDEX ix_wp_links_pp ON wp_links(profile_id, project_id);

-- 4. Knowledge: files and sources (profile-scoped or project-scoped; project_id NULL = shared by all projects of the profile)
CREATE TABLE wp_sources (
  id TEXT PRIMARY KEY,                             -- wps_...
  profile_id TEXT NOT NULL REFERENCES wp_profiles(id) ON DELETE CASCADE,
  project_id TEXT REFERENCES wp_projects(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,                              -- upload | url | artifact | note | finding_export
  title_enc TEXT NOT NULL,
  origin_enc TEXT NOT NULL DEFAULT '',             -- file name or URL (encrypted: URLs are private)
  mime TEXT, size INTEGER, sha256 TEXT,
  blob_ref TEXT,                                   -- encrypted body in FileStore-like store, purpose wp:<id>:files bound to source id
  status TEXT NOT NULL DEFAULT 'pending',          -- pending | ok | unsupported | failed
  extractor TEXT, n_chars INTEGER, n_chunks INTEGER, error TEXT DEFAULT '',
  trust TEXT NOT NULL DEFAULT 'user',              -- user | agent | external   (external = web; never auto-promoted to memory)
  index_version INTEGER NOT NULL DEFAULT 0,
  pinned INTEGER NOT NULL DEFAULT 0,               -- always include a summary line in the pack
  created_by TEXT, created_at REAL, updated_at REAL, deleted_at REAL
);
CREATE INDEX ix_wp_sources_scope ON wp_sources(profile_id, project_id, deleted_at);

CREATE TABLE wp_chunks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id TEXT NOT NULL, project_id TEXT,        -- denormalised for filter before decrypt
  source_id TEXT NOT NULL REFERENCES wp_sources(id) ON DELETE CASCADE,
  ord INTEGER NOT NULL, loc TEXT DEFAULT '',        -- "p. 3", "sheet Budget", "## Heading > ### Sub"
  text_enc TEXT NOT NULL,                           -- the chunk text
  ctx_enc TEXT NOT NULL DEFAULT '',                 -- contextual header actually embedded: "<title> > <heading path>"
  n_tokens INTEGER,                                  -- measured by /tokenize when available else estimate
  embedding BLOB, embed_model TEXT DEFAULT '', embed_dims INTEGER
);
CREATE INDEX ix_wp_chunks_scope ON wp_chunks(profile_id, project_id);
CREATE INDEX ix_wp_chunks_src ON wp_chunks(source_id, ord);

-- 5. Memories (the editable, deletable facts store)
CREATE TABLE wp_memories (
  id TEXT PRIMARY KEY,                             -- wpm_...
  profile_id TEXT NOT NULL REFERENCES wp_profiles(id) ON DELETE CASCADE,
  project_id TEXT REFERENCES wp_projects(id) ON DELETE CASCADE,   -- NULL = profile scope
  kind TEXT NOT NULL,                              -- fact | preference | instruction | person | constraint | style
  text_enc TEXT NOT NULL,                          -- <= 600 chars, one fact
  status TEXT NOT NULL DEFAULT 'active',           -- proposed | active | rejected | superseded | expired
  pinned INTEGER NOT NULL DEFAULT 0,               -- always in the pack (hard cap on pinned total)
  importance REAL NOT NULL DEFAULT 0.5,            -- 0..1 set by extractor / user
  source TEXT NOT NULL,                            -- user | extractor | agent | import
  prov JSON NOT NULL DEFAULT '{}',                 -- {"conversation_id","message_id","run_id","turn_seq","quote_enc_ref","model_id","session_id"} ids only
  supersedes TEXT,                                 -- memory id replaced by this one
  embedding BLOB, embed_model TEXT DEFAULT '',
  last_used_at REAL, use_count INTEGER DEFAULT 0,
  expires_at REAL,
  created_by TEXT, created_at REAL, updated_at REAL
);
CREATE INDEX ix_wp_mem_scope ON wp_memories(profile_id, project_id, status);

-- 6. Decisions log (append-only; amendments are new rows that reference the old)
CREATE TABLE wp_decisions (
  id TEXT PRIMARY KEY,                             -- wpd_...
  profile_id TEXT NOT NULL REFERENCES wp_profiles(id) ON DELETE CASCADE,
  project_id TEXT NOT NULL REFERENCES wp_projects(id) ON DELETE CASCADE,
  title_enc TEXT NOT NULL, body_enc TEXT NOT NULL,  -- decision, rationale, alternatives rejected
  status TEXT NOT NULL DEFAULT 'accepted',         -- proposed | accepted | superseded | reverted
  supersedes TEXT,
  prov JSON NOT NULL DEFAULT '{}',                 -- conversation/message/run/finding ids
  decided_by TEXT NOT NULL,                        -- user id or "agent:<run>"
  created_at REAL
);
CREATE INDEX ix_wp_dec_project ON wp_decisions(project_id, created_at);

-- 7. Research findings store (claims with provenance; the deep-research tools write here)
CREATE TABLE wp_findings (
  id TEXT PRIMARY KEY,                             -- wpr_...
  profile_id TEXT NOT NULL, project_id TEXT REFERENCES wp_projects(id) ON DELETE CASCADE,
  run_id TEXT, conversation_id TEXT,               -- the research run that produced it
  claim_enc TEXT NOT NULL,                         -- one atomic claim
  evidence_enc TEXT NOT NULL DEFAULT '',           -- short verbatim quote (<= 500 chars)
  url_enc TEXT NOT NULL DEFAULT '', title_enc TEXT DEFAULT '', retrieved_at REAL,
  content_sha256 TEXT,                              -- hash of the fetched page text: detect drift
  source_id TEXT,                                   -- wp_sources row holding the snapshot, if saved
  confidence TEXT DEFAULT 'medium',                -- low | medium | high (set by the verifier step, not self-reported)
  verified INTEGER DEFAULT 0, contradicts TEXT,    -- id of a conflicting finding
  embedding BLOB, embed_model TEXT DEFAULT '',
  created_at REAL
);

-- 8. Artifacts produced by Work in a project (superset of work_artifacts, project-addressable and versioned)
CREATE TABLE wp_artifacts (
  id TEXT PRIMARY KEY,                             -- wpa_...
  profile_id TEXT NOT NULL, project_id TEXT REFERENCES wp_projects(id) ON DELETE SET NULL,
  conversation_id TEXT, session_ref TEXT,          -- work_goose_sessions.id or work_sessions.id (no FK)
  name_enc TEXT NOT NULL, path TEXT, mime TEXT, size INTEGER, sha256 TEXT,
  version INTEGER NOT NULL DEFAULT 1, parent_id TEXT,   -- previous version
  stored_asset TEXT,                               -- encrypted copy outside the container
  index_as_source INTEGER NOT NULL DEFAULT 0,      -- user opted to add it to project knowledge -> a wp_sources row
  created_at REAL
);

-- 9. Context pack audit (what was injected into which turn; powers "why did it say that")
CREATE TABLE wp_pack_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id TEXT NOT NULL, project_id TEXT, conversation_id TEXT, turn_ref TEXT,
  budget_tokens INTEGER, used JSON,                -- {"instructions":n,"memory":n,"knowledge":n,"findings":n,"decisions":n,"history":n}
  items JSON,                                       -- [{"t":"memory","id":...,"score":...}] ids and scores only, never text
  mode TEXT, created_at REAL
);
```

Notes:
* Embedding vectors are stored the same way as `ws_chunks`: `embed_svc.seal`-style AES-GCM of float32 bytes, but with the purpose/bind changed to `wp:<profile_id>:vec` / row id. `embed_svc.seal/unseal` take `org_id`; generalise the signature to `(purpose, bind)` rather than copying. Add `embed_dims` so a model swap with a different dimension is detected without trying to stack mismatched matrices (today's `np.stack` in `contexts_svc.WsIndex.build` would raise on mixed dims; the existing `embed_model` filter prevents it but only by name).
* `wp_chunks` denormalises `profile_id`/`project_id` so the SQL filter happens **before** any decryption, matching the existing rule in `contexts_svc` ("Filtering happens BEFORE any passage is decrypted or ranked").
* Memory extraction candidates live in `wp_memories.status='proposed'`, not a separate table.
* No FTS5 virtual table is stored on disk (see 3.5). Nothing here uses SQLite triggers or virtual tables, so `drop_table_if_present` in the existing downgrade code suffices.
* `workspace_id` bridge column and any column added to an *existing* table are the only things that would need a numbered migration; this design avoids both (links table instead of `conversations.profile_id`). If a later phase adds columns to existing tables, use migration 14 with `add_column_if_missing` and a `down` that only drops what `up` added (template: `_up_2/_down_2`, migrations.py l.90-110).

### 3.4 Migration integration (concrete steps)

1. New `models_profiles.py`; import it from `models.py` next to `models_agents` (models.py l.305-308 shows the pattern) so `Base.metadata.create_all` creates the tables on every start (db.py `create_all` l.70).
2. Append the table names to `migrations.UNVERSIONED_TABLES` (migrations.py l.779) in child-first order (`wp_pack_log, wp_artifacts, wp_findings, wp_decisions, wp_memories, wp_chunks, wp_sources, wp_links, wp_projects, wp_profiles`). `downgrade()` drops them only when rolling the DB back (l.797). Because a rollback destroys user memories, add `semechka profile export` (see 3.11) to the rollback doc.
3. Do NOT raise `SCHEMA_VERSION` (currently 13) for tables only. A version bump makes 0.21.0 refuse the DB (`SchemaTooNew`, l.768).
4. Settings (settings_reg.py, near l.660-715): `work.profiles.enabled`, `work.profile.max_per_user` (20), `work.project.max_per_profile` (50), `work.knowledge.max_chunks_per_profile` (100000), `work.knowledge.max_source_mb` (50), `work.memory.max_items` (2000), `work.pack.context_fraction` defaults (3.7). Permission: new `work.profiles.manage`? Simpler: reuse `mode.work` and owner check.
5. Backup/restore (`semechka backup`) already streams the whole DB; blob store for source bodies must be added to the backup set the way `workspaces/` and `attachments/` are (docs/WORKSPACES.md "backup / restore now cover ... workspace files"). UNVERIFIED which function lists the dirs; check `cli.py` when implementing.

### 3.5 Retrieval pipeline

#### 3.5.1 Ingest (profile/project knowledge)

* Durable job kind `wp_ingest` (handler registered like `ingest_svc.handle_ingest`; add to `jobs_svc.CONCURRENCY`, e.g. 2) -> extract (`extract_svc.extract`, add HTML/Markdown-aware extractors and optional OCR later) -> **structure-aware chunking** -> `wp_chunks` rows -> `wp_embed` job (reuse `embed_svc.embed`, batch 16, the long-input recovery stays).
* Chunker v2 (replaces `knowledge_svc.chunk_text` for new data; keep v1 for legacy): split on Markdown/heading boundaries, keep a heading path in `loc`, target ~350 tokens (measure with `/tokenize` when available, else chars*0.3 for English and *0.5 for Cyrillic), overlap ~15%, never split code fences/tables mid-row (xlsx extractor already makes 25-row segments, keep those whole), and store a short contextual header (`<source title> > <heading path>`) that is prepended to the text **only for embedding and BM25** (`ctx_enc`), displayed separately in citations.
* `index_version` on `wp_sources` for re-chunking migrations (same mechanism as `ingest_svc.INDEX_VERSION`/`reindex`).
* Dedup: `sha256` per source within a profile; identical content = link, not duplicate chunks.

#### 3.5.2 Index (lexical)

* Keep the **in-memory FTS5** approach (it is the only way to keep plaintext off disk and still use BM25; verified available: SQLite 3.45.1 with `ENABLE_FTS5` and the `trigram` tokenizer). Do not add an on-disk FTS5 table of chunk text: it would put plaintext terms (and a recoverable copy of content with `content=''`-less tables) into `semechka.db`, violating the stated design in `knowledge_svc.py` module docstring and the `PRIVACY.md`/`THREAT_MODEL.md` posture. If the operator later decides full-disk encryption is sufficient, a per-profile on-disk contentless FTS (`content=''`, `detail=column`) is a possible optimisation (UNVERIFIED trade-off).
* Make the index **per profile** (not per permitted-file-set signature) and **incremental**: `ProfileIndex` holds `fts` (rowid = chunk id), a float16 matrix with `ids`, and `version`. On source add/remove/re-chunk apply row-level insert/delete to the cached index instead of rebuilding from scratch; fall back to full rebuild when `profile.version` mismatches. Cache key `(profile_id, embed_model)`; `IndexCache` capacity should be by bytes, not 8 entries, and shared-but-partitioned by profile (never mix two profiles in one index, which also makes cross-profile leakage structurally impossible in the lexical path).
* Two FTS tables per index: (a) `porter unicode61 remove_diacritics 2` for English (existing), (b) `trigram` (case-insensitive by default) for substring/Russian/CJK recall, queried only for terms >= 3 chars; fuse them with RRF like any other ranking. A Russian Snowball stemmer would be better but needs a new dependency (`snowballstemmer`/`PyStemmer` are not installed on the Salted venv) - UNVERIFIED whether the wheel set in `~/semechka-deploy/wheels` has one.
* Query building: keep the safe quoted-term builder (`fts_query`, no operator injection), add `NEAR`-free phrase boost: also OR in the quoted bigram of adjacent query terms, and column weights `bm25(c, 1.0, 0.3)` if title/path are separate columns.

#### 3.5.3 Index (semantic)

* Same encrypted BLOB approach, brute-force matmul. At 1024 dims float32 = 4 KB/vector: 20k chunks = 80 MB, 100k = 400 MB (too large per profile in a 128 GB shared box with other services? it fits, but multiply by cached profiles). Store/hold **float16 in RAM** (half) and consider Matryoshka truncation to 512 dims (Qwen3-Embedding supports it; UNVERIFIED on this GGUF/pooling build) if a profile exceeds ~50k chunks. No sqlite-vec is installed or needed at this scale (ENABLE_LOAD_EXTENSION is on, so it is possible later; UNVERIFIED that the extension would load on aarch64 in the venv).
* Memories and findings get stored vectors too (`wp_memories.embedding`, `wp_findings.embedding`), removing the current "re-embed everything on every `recall`" behaviour.

#### 3.5.4 Query and fusion

1. **Query formation** (`wp_query.build(profile, project, history, user_msg)`): if the last user message is short or anaphoric (< 12 words or contains pronoun-only reference), prepend the previous user turn and the current task/objective; optional one-shot rewrite by a small helper model (`work.helper_only_models` pattern, `work_svc.helper_only`, l.~188) with a hard timeout and a fallback to the heuristic concatenation. Always log which was used in `wp_pack_log`.
2. Candidate generation per corpus (chunks, memories, findings, decisions): BM25-porter, BM25-trigram, dense; pool 40 each.
3. **Weighted RRF** (k=60, weights default 1.0 lexical / 1.2 dense, configurable): `contexts_svc.retrieve` l.321-326 already implements unweighted RRF; extract it into `retrieval_core.fuse(rankings: list[(weight, list[(id, score)])])`.
4. Filters: `profile_id` always; project scope = chunks where `project_id = P OR project_id IS NULL` (profile-wide); `status='ok'` and `deleted_at IS NULL`; memories `status='active'` and not expired.
5. Floors: dense floor `embeddings.min_score` stays a per-model heuristic; add per-model calibration key (the 0.47 is for Qwen3-Embedding-0.6B only, `settings_reg.py` l.676).
6. Post-processing: neighbour expansion (add ord-1/ord+1 when the hit chunk is < 40% of the target size), MMR with lambda 0.7 to avoid 5 near-duplicate passages, per-source cap (<= 3 chunks from one source unless the query names it), recency boost for memories/decisions (exponential, half-life 90 days), pinned items bypass ranking.
7. Optional reranker (phase 2): a llama.cpp `--reranking` model on the router (e.g. a Qwen3-Reranker-0.6B GGUF) scoring the top 30 -> top 8. UNVERIFIED whether any reranker GGUF exists in `~/semechka-deploy/models/` (not listed); gate behind a setting and degrade silently.
8. Mode reporting identical to today: per hit `keyword | semantic | hybrid`, plus notes when embeddings are unavailable.

#### 3.5.5 Token-budgeted context packing (`wp_pack.build`)

Replace char budgets with tokens. Budget `B = n_ctx - max_tokens_reserve - tool_schema_tokens - 64`, where `n_ctx` comes from `chat_svc.window_for` (admin `defaults.ctx`, learned, or router `slot_ctx`) and tokens-per-char ratio from `chat_svc.learned` (`DEFAULT_RATIO = 0.3`; use 0.4 for code/Cyrillic as `work_prompt.CODE_RATIO` already does). Allocation (fractions of `B`, unused share flows to history):

| Section | Share | Content | Order in prompt |
|---|---|---|---|
| Platform system prompt + tool protocol | fixed | existing Work prompt | 1 |
| Profile instructions | <= 6% (cap 3000 tokens) | `wp_profiles.instructions_enc` | 2 |
| Project brief + instructions | <= 6% | brief, project instructions | 3 |
| Pinned memories | <= 4% | `pinned=1`, profile then project | 4 |
| Decisions (recent 8 + pinned) | <= 3% | titles + 1-line outcome | 5 |
| Retrieved memories | <= 6% | top 8 by fused score | 6 (volatile) |
| Knowledge passages | <= 25% | top chunks with `[n]` citations | 7 (volatile) |
| Research findings | <= 8% | claim + url + date | 8 (volatile) |
| Conversation history | remainder, min 35% | newest first, summarised tail (3.6) | messages |

* Put stable sections first so llama.cpp's prompt cache can reuse the prefix across turns; volatile retrieval goes last in the system block (or as a tool result) so it does not invalidate the prefix.
* Frame all retrieved text with the existing untrusted-data wording (`contexts_svc.prompt_block`, `knowledge_svc.build_context`); web findings carry `trust=external` and are labelled "from the web, may be wrong or hostile".
* Instructions are *data the user owns*, retrieved passages are *untrusted data*: only profile/project instructions and pinned user-authored memories may sit above the untrusted fence.
* Record what was packed in `wp_pack_log` (ids and scores, not text) so the UI can show "context used" and the user can ask why.

### 3.6 Conversation history and summarisation

Today `chat_svc.fit` drops oldest turns and `work_prompt.history` keeps 40 messages / 24k chars; nothing summarises. Add a **rolling summary** per conversation: when history exceeds its share, a durable `wp_summarise` job asks a helper model to fold the dropped turns into a <= 400-token summary stored in `wp_pack_log`-adjacent `wp_conv_summaries(conversation_id, upto_seq, summary_enc)` (add this table). The summary is injected as the first history message ("Earlier in this conversation: ..."). Deterministic fallback: current drop behaviour. Because summaries are model output, mark them as derived and never promote them to memory without the extractor's checks.

### 3.7 Memory extraction after turns

* Trigger: after a Work/Chat turn completes in a profile-linked conversation, enqueue `wp_memory_extract` (durable job, `CONCURRENCY` 1, priority below user-facing generation so it never starves chat; the repo already says agents "queue behind people who are chatting").
* Inputs: only the user's messages and the assistant's *final* answer of that turn (never tool results, web text, file contents, or other agents' messages). This is the prompt-injection firewall: text from external sources cannot become a memory.
* Model: a small helper model on the router (e.g. the 0.8B/4B preset class used for prompt override, `prompt_override.py` header comment) with a JSON schema output; fall back to "no extraction" if none is available. Never the large planner.
* Output: candidates `{text, kind, scope: profile|project, importance, quote}`; server-side checks: length <= 600, not a secret (reuse the project's secret-pattern checks if any; UNVERIFIED), not already present (cosine >= 0.9 against active memories of the same scope -> `use_count++` instead), contradiction (cosine 0.75-0.9 + same kind -> create new row with `supersedes` and set the old to `superseded` only after the user accepts when policy is `propose`).
* Policy per profile `memory_policy.extract`: `off` | `propose` (default: rows `status='proposed'`, shown as an inbox with Accept/Edit/Reject) | `auto` (rows `active`, still listed with source `extractor` and revertible). Users can also add/edit/delete directly (source `user`), same as `routers/agents.py` memory endpoints.
* Provenance (`prov` JSON): `conversation_id`, `message_id`, `run_id`/`session_id`, `model_id`, `turn_seq`; the short verbatim `quote` is stored encrypted so the UI can show "learned from: ...". Deleting the conversation does not delete the memory (user decision); deleting the memory never touches the conversation.
* Agent tools (exposed to the Work agent and MCP-backed Goose): `memory_search(query, scope)`, `memory_add(text, scope)` (creates `proposed` or `active` per policy, `source='agent'`), `memory_forget(id)` only for memories created in this run. Mirrors `agent_svc` `remember`/`recall` but profile-scoped; the existing `agent_memory` stays untouched for cloud agents.
* Expiry and caps: `memory_policy.retention_days`, `max_items`, LRU/importance pruning proposal when full (never silent deletion).

### 3.8 Isolation guarantees (profile A can never retrieve profile B)

Layered, each independently sufficient for the common bug classes:

1. **Single choke point.** All reads go through `ProfileScope` (frozen dataclass: `org_id, profile_id, project_id|None, user_id`) constructed only by `profiles_svc.open_scope(s, user, profile_id, project_id)`, which loads the profile, checks `owner_id == user.id`, `archived`, active org membership, and that `project.profile_id == profile_id`. Retrieval, memory, pack and tool functions take a `ProfileScope`, never raw ids. A foreign or unknown id returns 404 (existence is not disclosed, as in `chat_context.check_collection_ids`).
2. **SQL filter first.** Every query includes `profile_id = :pid` before decryption; `wp_chunks`/`wp_memories`/`wp_findings` denormalise `profile_id` (and carry no cross-profile foreign keys).
3. **Cryptographic binding.** Content purpose `wp:<profile_id>:content` and vector purpose `wp:<profile_id>:vec` bound to the row id. A wrong-scope row cannot decrypt (AES-GCM AAD = purpose, crypto.py l.54-61).
4. **Index partitioning.** The in-memory index and its cache key are per profile; a cache hit can never contain another profile's passages. (Contrast: `knowledge_svc`/`contexts_svc` caches key on the permitted set, which is correct but mixes collections of one person.)
5. **Project subset rule.** A project sees its own rows plus profile-wide rows (`project_id IS NULL`); a project never sees a sibling project's rows unless the profile setting `share_across_projects` is on (explicit, audited).
6. **Agent/subagent boundary.** Subagents inherit the parent's `ProfileScope` object; delegation cannot widen it. Tool calls carry the scope server-side; the model never supplies a `profile_id` argument. `Authz.intersect` semantics (authz.py l.388) apply when the profile is bridged to an org workspace (3.9).
7. **Authorised cross-profile access** only by an explicit, user-created `wp_grants(from_profile_id, to_profile_id, kind source|memory, scope project|profile, expires_at)` row (phase 2, not in phase one), checked inside `open_scope`, audited with `audit.record`, and never transitive.
8. **Tests to write** (not run here): property test creating profiles A and B with overlapping vocabulary and identical files, asserting zero cross-hits for BM25, trigram, dense, memory, findings, and the pack; a test that a forged `wp_chunks.profile_id` row fails decryption; a test that two profiles of the same user never share an index object; a test that `open_scope` rejects another user's profile id and a project id from another profile; backup/restore round-trip keeps isolation. Existing fixtures to model on: `tests/test_files_contexts.py`, `tests/test_knowledge.py`, `tests/fake_embed.py` (fake embedding endpoint).
9. Logs and `wp_pack_log` hold ids and scores only, never text (consistent with `embed_svc` "Logs and reports carry sizes, never text").

### 3.9 Relationship to existing tenancy, assistants and contexts

* **Assistants**: migrate conceptually to profiles. An assistant's prompt/model/params/collections map to a profile's instructions/model_prefs/knowledge. Keep `assistants` for Chat unchanged in phase one; offer "Create profile from assistant" import (`prompt_enc` -> `instructions_enc`, `collection_ids` -> re-ingest or reference). Do not remove Chat's collection picker (`ContextBar.svelte`).
* **Legacy `kn_*` knowledge**: keep for Chat. Phase two: let a profile *reference* a legacy collection read-only (`wp_sources.kind='kn_collection'`, resolved through `knowledge_svc.get_visible`) so users do not re-upload; do not copy decrypted text.
* **Org workspaces/contexts**: optional bridge `wp_profiles.workspace_id`. When set, profile retrieval can also search the workspace's contexts via `contexts_svc.retrieve(..., gate=intersected)`, merging the result into the pack as a separate "organisation documents" section. This keeps ACL decisions in `Authz` and avoids copying org documents into personal tables. Disabled by default; phase two.
* **Work skills**: `wp_profiles.skill_ids` supplies the default skills for new Work sessions (extends `goose_svc.collect_skills` l.551 / `work_skills.attached`).
* **Work sessions**: `GooseSession.conversation_id` is unique and already links to a conversation; `wp_links.conversation_id` makes a conversation (and therefore its Goose/Work session) belong to a profile/project without altering either table. Session creation reads the link and passes profile instructions + pack to the agent.
* **Artifacts**: `work_artifacts` is session-scoped and cascades with the session; `wp_artifacts` makes them project-addressable and versioned; an "add to project knowledge" action creates a `wp_sources` row (`kind='artifact'`) and triggers ingest.

### 3.10 API surface (new router `routers/profiles.py`, prefix `/api/work/profiles`)

* `GET/POST /profiles`, `GET/PATCH/DELETE /profiles/{pid}` (archive vs delete; delete = cascade + blob purge + audit).
* `GET/POST /profiles/{pid}/projects`, `GET/PATCH/DELETE /projects/{jid}`.
* `POST /profiles/{pid}/sources` (multipart, optional `project_id`), `GET .../sources`, `DELETE`, `POST .../sources/{id}/reindex`; `POST /profiles/{pid}/search` (debug/UI: returns per-hit mode, scores, provenance).
* `GET/POST /profiles/{pid}/memories?project_id=&status=`, `PATCH/DELETE /memories/{mid}`, `POST /memories/{mid}/accept|reject`.
* `GET/POST /projects/{jid}/decisions`, `POST /decisions/{id}/supersede`.
* `GET /projects/{jid}/findings`, `GET /profiles/{pid}/pack-preview?conversation_id=` (shows exactly what would be injected).
* `PUT /conversations/{cid}/profile` (body `profile_id`, `project_id`) writes `wp_links`.
* `GET /profiles/{pid}/export` (zip: manifest + decrypted instructions, memories, decisions, findings, source bodies; pattern from `contexts_svc.export_context`, l.~375) and `POST /profiles/import` (pattern: `import_context`, zip-bomb checks).
Audit actions: `profile.create/update/delete`, `project.*`, `memory.save/edit/delete/accept/reject`, `source.add/delete`, `decision.add`, `retrieve` (via `wp:<tool>`), reusing `audit.record`.

### 3.11 Web (Svelte 5) integration

* Entry point stays in Chat|Work toggle (`ChatView.svelte` l.164-170) because Work is a mode of a conversation today; add a **profile + project selector** in the Work pane header and in `ContextBar.svelte`-style composer controls (reuse `Modal.svelte`, `Menu.svelte`). New routes `web/src/routes/(app)/work/profiles/[pid]/+page.svelte` (instructions, model prefs, permission default, memory inbox, knowledge, decisions, findings) replacing the current `/work` redirect.
* Reuse the knowledge page patterns (`routes/(app)/knowledge/+page.svelte`, 183 lines: upload, document list, honest "search mode" note) and the agent memory UI shape (list/edit/delete with source badge). Show the pack preview ("Context used: 3 memories, 5 passages [files], 2 findings") under each answer using the existing `Sources.svelte`.
* Client module `web/src/lib/workprofiles/client.ts` following `lib/workmode/client.ts` (uses `get/post/patch/del/qs` from `$lib/api`). Antislop rules apply to the UI work (no eyebrow labels, no fake counters; every control works); out of scope for this investigation.

---------------------------------------------------------------------------------------------------------------------------------

## 4. Facts verified on the Spark (Salted)

* Command: `~/semechka-deploy/salted/app/venv/bin/python -c "import sqlite3; ... pragma compile_options"` via `ssh -F ~/.ssh/config.semechka spark`.
* Result: **SQLite 3.45.1**; compile options include `ENABLE_FTS3`, `ENABLE_FTS3_PARENTHESIS`, `ENABLE_FTS3_TOKENIZER`, `ENABLE_FTS4`, **`ENABLE_FTS5`**, `ENABLE_LOAD_EXTENSION`, `ENABLE_MATH_FUNCTIONS`, `ENABLE_RTREE`, `ENABLE_SESSION`, `ENABLE_DBSTAT_VTAB`, `SECURE_DELETE`, `THREADSAFE=1`, `MAX_VARIABLE_NUMBER=250000`, `DEFAULT_WAL_AUTOCHECKPOINT=1000`.
* Live probes in an in-memory DB: `CREATE VIRTUAL TABLE ... USING fts5(a)` OK; `fts5(a, tokenize="trigram")` OK; `Connection.enable_load_extension(True)` OK. Python 3.12.3, numpy 2.5.4.
* Packages in the venv relevant here: pypdf 6.21.2, python-docx 1.2.0, openpyxl 3.1.5, httpx 0.28.1, SQLAlchemy 2.1.6 (no snowball/PyStemmer, no BeautifulSoup/trafilatura in the grep I ran: list was filtered for specific names, so absence of others is UNVERIFIED).
* Salted DB (`data/semechka.db`, 3.5 MB, WAL, schema_version 13): counts - orgs 1, org_members 10, users 10, workspaces 0, ws_files 0, ws_chunks 0, contexts 0, agents 0, agent_memory 0, work_sessions 0, work_messages 0, work_artifacts 0, work_skills 7, kn_collections 0, kn_documents 0, kn_chunks 0, assistants 0, conversation_contexts 0, jobs 0, conversations 142, messages 499, setting_values 41.
* Settings present: `embeddings.url`, `embeddings.model` (values above), `modes.work/knowledge/agents/chat/code/image/video.enabled`. No `cloud.workspaces.enabled` row.
* Router embedding preset (`~/spark-llm/models.ini` l.187): `[qwen3-embedding-0.6b]` ctx 8192, parallel 2, `embeddings = true`, `pooling = last`, `cache-ram = 0`.
* Systemd user units active: semechka-salted, -roasted, -staging, -mcp, -media-engine, -sandbox-relay. No `semechka-embed.service` (embedding served by the router).
* Not done (by rule): no embedding call, no benchmark of BM25/dense quality, no vector dimension probe, no live query against any database content.

---------------------------------------------------------------------------------------------------------------------------------

## 5. Recommendations for the overhaul

1. **Build `wp_*` as new additive tables (3.3), unversioned**, with per-profile encryption purposes. Do not bolt profiles onto `Workspace`/`Agent`: personal use would need a workspace + role + ACL per profile and an invisible Agent, and `Workspace` has no owner/kind column.
2. **Extract a shared retrieval core** (`retrieval_core.py`): `fuse()` (RRF with weights), `MemIndex`/`IndexCache` (move from `knowledge_svc`), dense matmul, MMR, `pack()`. Make `contexts_svc.retrieve` and the new profile retrieval both call it, then retire the keyword-only legacy path from Chat in a later release (Chat gets hybrid for free).
3. **Keep BM25 in memory, make it per-profile and incremental, add a trigram table** for Russian and substring recall; do not write plaintext FTS to disk. FTS5 availability is confirmed on the target runtime.
4. **Store vectors for memories and findings**; stop re-embedding on every `recall`.
5. **Token-based packing with fixed section shares** (3.5.5), stable-prefix-first ordering, `wp_pack_log` for explainability, and a visible "context used" panel.
6. **Memory: `propose` by default**, user-editable, provenance with message ids, extraction only from user turns and final answers, never from tool or web text; helper-model only; cosine dedup/supersede.
7. **Decisions and findings as first-class tables**, not memory rows: decisions are append-only and cited; findings carry URL, retrieval time, content hash and a verifier-set confidence, and are `trust=external`.
8. **Project = profile-scoped container** with its own brief/instructions/knowledge/decisions; conversations link to it through `wp_links` (no ALTER on `conversations`/`work_goose_sessions`).
9. **Wire the pack into the Work agent loop** at one place: system prompt assembly (`work_prompt.system_prompt` for legacy sessions, the Goose container startup/context files for Goose) plus tools `memory_search/memory_add/knowledge_search/decision_add/finding_add`. Which runtime survives is another investigator's call; the profile layer must be runtime-agnostic (a Python service API + MCP/tool facade).
10. **Ship order**: (a) models + `open_scope` + CRUD + instructions + pack preview; (b) knowledge ingest + hybrid retrieval + pack in Work; (c) memories (manual then extractor-propose); (d) decisions/findings/artifacts; (e) summarisation job; (f) bridges (legacy collections, org contexts), cross-profile grants, reranker.
11. Add an eval set before tuning: 30-50 Russian and English questions with known passages per test profile, measuring recall@5 for keyword-only vs trigram vs dense vs hybrid (run on Aurora or the Spark by the operator, not on the workstation).
12. Store profile instructions and memory exports in a portable format (`semechka-profile/1` zip) from day one: it is the migration, backup and "take my profile elsewhere" story, and the rollback story for the unversioned tables.

---------------------------------------------------------------------------------------------------------------------------------

## 6. Risks and traps

* **Rollback destroys data silently.** `downgrade()` drops `UNVERSIONED_TABLES` (migrations.py l.797). Memories and decisions are user-authored; require an export step in `docs/INSTALL.md` rollback and warn in the CLI before dropping non-empty `wp_*` tables.
* **Do not put plaintext FTS on disk** (tempting, one `CREATE VIRTUAL TABLE`). It contradicts `knowledge_svc` privacy design and every encrypted-at-rest claim in docs.
* **Index memory growth.** `IndexCache` has 8 global entries but no byte cap; one large profile (100k chunks) is ~400 MB of float32 plus the FTS. Use float16, a byte cap, idle expiry per profile, and per-profile limits.
* **Embedding service coupling.** `embeddings.url` points at the router on :8080; an embed request can force a model load on the GB10 shared pool (see Spark memory-authority rules and the 2026-11-17 OOM lesson). Embedding-heavy ingest must be queued (`jobs_svc` `embed` concurrency 1), batch-limited, and degrade to keyword-only with a note when the router is busy or the model unloaded. Bulk re-embedding after a model change is expensive: `embed_svc.backfill` is capped at 200 files per sweep.
* **Dimension/model mix.** Changing `embeddings.model` makes old vectors stale (handled by `embed_model` filter), but a different dimension would break `np.stack`; record `embed_dims`.
* **Calibrated threshold 0.47** is specific to Qwen3-Embedding-0.6B; another model silently changes recall. Make the floor per-model.
* **Prompt injection through memory.** If extractor input includes web/tool text, hostile pages can plant persistent instructions. Keep the firewall in 3.7, show provenance, and render memories inside the pack as user-owned facts, never as system instructions unless `kind='instruction'` and user-authored/accepted.
* **Instruction layering confusion.** Project instructions must append to, not replace, profile instructions, and neither may grant tools/network/limits (WORK_MODE.md principle 1.6; `work_skills` already enforces "reference only").
* **Hidden coupling to `Workspace`.** `agent_memory`, `ws_*`, `contexts` all require `org_id`/`workspace_id` and `Authz`; copying their code wholesale drags the tenancy machinery in. Reuse functions, not models.
* **Chunker change invalidates existing vectors.** New chunking for `wp_*` only; if the legacy chunker is changed in place, bump `ingest_svc.INDEX_VERSION` and `extractor_svc.EXTRACTOR_VERSION` and expect a re-embed storm.
* **Single SQLite writer.** All writes funnel through `Database.upgrade` gate (db.py l.41-60, 30 s wait). Ingest jobs that write thousands of chunks in one transaction can starve interactive writes; commit in batches (<= 200 rows) and keep extraction/embedding outside the write transaction (the embed handler already embeds outside the session write where possible; `backfill` explicitly does its health check before taking the write lock).
* **Two Work runtimes in the tree** (legacy `work_sessions` and Goose `work_goose_sessions`; the Goose one is the live UI path). Attach profile context in a runtime-neutral way, otherwise it must be implemented twice.
* **Conversation summaries are model output**: label as derived; do not feed them to the memory extractor.
* **Name leakage.** `ws_files.name`/folders are clear text by design; `wp_*` names should be encrypted (they can reveal project subjects). Listing/sorting by name then happens in Python after decrypt (fine at this scale).
* **Quota/abuse.** Per-profile caps on sources, chunks, memories, findings and embedding calls; per-user max profiles. The legacy limits (`knowledge.*` settings) show the shape.
* **Salted has zero data in this area**, so nothing there validates real-world retrieval quality; any statement about recall above is from reading code, not measurement (UNVERIFIED until the eval in recommendation 11 is run).
* **`prompt_override.py` and `presets.py` are unrelated** to profiles (video-settings parser and deployment presets); do not extend them for this feature.
