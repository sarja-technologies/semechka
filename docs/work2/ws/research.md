# Workstream research: deep-research toolset (branch work2/research)

Status 2026-11-30. Built on contracts.py (ResearchClient, ExecBackend.browser, ToolSpec/ToolCtx/ToolResult) and the shared
tables wk_sources, wk_run_cache, wk_exec_sessions, wp_findings. No shared file was edited; no table or column was added.

## File map
| File | Purpose |
|---|---|
| `backend/semechka/work/websafety.py` | URL/address guard, untrusted envelope, sanitising and injection detection, per-host limiter, robots cache |
| `backend/semechka/work/sources.py` | source ledger (wk_sources), citation numbers, run cache, extracted-text store, lexical `find_support` |
| `backend/semechka/work/tools/research.py` | `research_tools()` and the 17 tool handlers, academic normalisers, browser session handling |
| `backend/semechka/work/research_prompts.py` | playbook strings and builders for lead / researcher / verifier |
| `backend/tests/test_work2_research.py` | 90 tests (fakes for ResearchClient and ExecBackend only) |
| `scripts/check_research_apis.py` | one real request each to arXiv, Crossref, OpenAlex through plain httpx |

## Exported interfaces
```python
# tools/research.py
research_tools() -> list[ToolSpec]
browser_risk(tool: str, args: dict) -> str | None            # also ToolSpec.risk of browser_click/type/press
latest_screenshot(st, s, *, run_id, profile_id, session_id) -> bytes | None     # PNG for GET /browser/{bid}/screenshot
close_browser_sessions(st, backend, *, run_id, agent_id=None) -> int  (async)    # call when an agent/run ends
get_report(st, s, *, run_id, profile_id, report_id) -> str | None
extract_citations(markdown: str) -> list[int]
parse_arxiv(xml) / parse_crossref(json_text) / parse_openalex(json_text) / parse_semantic_scholar(json_text) -> list[dict]
# sources.py
record_source(st, s, *, run_id, profile_id, project_id, agent_id, url, final_url="", title="", kind="web", status_code=None,
              content_sha256="", snippet="", meta=None, text=None) -> WkSource          # dedupe per run by (final_url, sha256)
record_source_ex(...same...) -> tuple[WkSource, bool]                                    # bool = newly created
list_sources(st, s, run_id=None, project_id=None, *, profile_id=None, include_skipped=False) -> list[WkSource]  # ValueError if unscoped
citation_number(row) -> int | None ; source_by_number(s, run_id, n) ; resolve_refs(s, run_id, refs) -> (rows, unresolved)
source_view(st, row, with_snippet=True) -> dict ; source_text(st, s, row) -> str
cache_key(tool, args) -> sha1 hex ; cache_get/cache_put(st, s, *, run_id, profile_id, tool, args[, value])
blob_put/blob_get(st, s, *, run_id, profile_id, key[, text])   # named text blobs in wk_run_cache (texts, screenshots, reports)
find_support(st, s, *, run_id, profile_id, claim, limit=8, per_source=2) -> dict
# websafety.py
check_url(url) -> (normalised_url, host)  raises UrlRefused(code, message) ; normalise_url ; prepare_untrusted(text) -> (text, reasons)
envelope(body, *, source, sha256, reasons=None) ; HostLimiter ; LIMITER ; RobotsCache ; ROBOTS ; USER_AGENT = "SemechkaResearch/1"
# research_prompts.py
lead_playbook(depth="standard", *, max_sources=None, academic=True, code_analysis=True) ; researcher_system(*, academic=True, browser=False)
researcher_brief(topic, questions, *, exclude="", context="") ; VERIFIER_SYSTEM ; verification_brief(claims) ; quick_answer_guidance()
UNTRUSTED_CONTENT_RULES, SOURCE_RULES, FINDING_RULES, REPORT_RULES, SUBAGENT_RETURN_RULES
```

## Tools (name, effect, requires)
read: `web_search`{search}, `fetch_url`{fetch}, `read_pdf`{fetch}, `academic_search`{fetch}, `list_sources`, `cross_reference`.
browser_read: `browser_open`, `browser_goto`, `browser_scroll`, `browser_screenshot`, `browser_extract`, `browser_close`
(all {browser}). browser_act: `browser_click`, `browser_type`, `browser_press` (with `risk`). propose: `record_finding`, `compile_report`.
`browser_close` is an addition to the brief (hygiene; sessions also expire by TTL).

Behaviour worth knowing:
* **Untrusted envelope**: every web/PDF/browser/search/academic text reaches the model as
  `<untrusted_content source="..." sha256="...">...</untrusted_content>` followed by a one-line reminder. Forged envelope tags, tool-call
  syntax, chat-template tokens and role headers inside the text are replaced by `[removed: tool-call or role markup]`; control, bidi and
  zero-width characters are removed. Instruction-like text sets `ToolResult.data["taint"]=True` and `taint_reasons` (labels), and a one-line
  notice is placed outside the envelope. Hits never block the content. Tool results change nothing about permissions.
* **Citation numbers**: `meta["n"]` per run, assigned at first record, never reused. The tool output tells the model "Recorded as source [n]".
  Skipped sources (robots refusal) are stored with `meta.skipped` and get no number.
* **Replay**: search/fetch/academic results and extracted text live in wk_run_cache (encrypted, purpose `wp:<profile_id>:content`). A replay
  in the same run returns the same pages and the same numbers. Failures are not cached.
* **Etiquette**: per-host bucket 1 req/s burst 3 (arXiv 3 s spacing, Crawl-delay honoured up to 10 s); robots.txt per origin cached 24 h
  (4xx = allowed, unreachable/5xx = allowed but `robots` state `unavailable` is recorded in the source meta); academic API hosts skip robots;
  ports limited to 80/443/8080/8443; http(s) only; no credentials in URLs; localhost, single-label and `.local/.internal/.lan/...` names and
  any non-public IP literal (incl. 0x7f.1, 2130706433, ::ffff:10.0.0.1, 100.64/10) are refused before a request; redirects landing on such
  addresses are rejected after the fact too.
* **cross_reference** is lexical: sentences containing >= half the claim's key terms, and every number of the claim. It finds evidence to read;
  it does not judge it. `record_finding` warns when a "verified" finding cites sources with no matching sentence.
* **compile_report** refuses unresolved `[n]` (code `unresolved_citations`, `data.unresolved`) and reports with no citation. It returns a
  short content (stats + bibliography + `report_id`) and the full Markdown in `data["markdown"]` (kind `report`); also stored as blob
  `report:<id>` (`get_report`). Bibliography: `[n] Title. URL (retrieved YYYY-MM-DD, sha256 12-hex)`.
* **Browser**: one session per (run, agent) in wk_exec_sessions (`kind='browser'`, template `browser`, network `egress`). Actions sent to
  `ExecBackend.browser(remote_id, action)` are `{"action": "goto"|"click"|"type"|"press"|"scroll"|"screenshot"|"extract", ...}` with fields
  `url`, `selector`/`text`, `text`/`clear`/`submit`, `key`, `direction`/`amount`, `full_page`, `selector`. Screenshots are stored as a blob
  (`shot:<exec_session_id>`), never returned to the model; `data.screenshot_ref` points to it. Page text is recorded as a source (kind `browser`).
  `ExecUnavailable` marks the session `lost` and tells the model to call `browser_open` again.

## Integration notes for other workstreams
* **workhost client** (`ResearchClient`): `fetch` must return, for `json`/`xml`/`text/plain` content types, the RAW body in `text` (the
  academic tools parse it; robots.txt too). The user agent sent upstream must be `websafety.USER_AGENT`. `fetch` response keys used:
  `final_url, status, content_type, title, text, byline, published, links[{url,text}|str], bytes_sha256, text_sha256, retrieved_at,
  pdf{pages,page_texts[]}, truncated`. `search` keys: `results[{url,title,snippet,engine,published}], engines_failed[]`.
  `ExecBackend.browser` response keys used: `url, title, text, links, screenshot_b64`. There is no `headers` parameter on `fetch`, so
  Semantic Scholar (needs `x-api-key`) is skipped unless `ctx.extra["semantic_scholar_key"]` AND an async
  `ctx.extra["semantic_scholar_get"](url, headers) -> str` are provided by the engine.
* **engine**: register `research_tools()`; honour `ToolSpec.risk` for browser_act; read `data["taint"]` to escalate sensitive tools; when an
  agent finishes call `close_browser_sessions`. `compile_report` returns `data["markdown"]`: publish_artifact should accept it (or
  `report_id` via `get_report`). Each tool call needs its own `ctx.idempotency_key` (record_finding dedupes replays on it). Provide
  `GET /browser/{bid}/screenshot` through `latest_screenshot`. `source_added` and `browser_update` events are emitted through `ctx.emit`.
  Per-run budgets (searches/fetches/bytes) are NOT enforced here; they belong to the run counters.
* **knowledge**: `record_finding` calls `add_finding` from `semechka.work.knowledge` / `.profiles` / `.findings` if it exists and accepts
  keyword arguments `profile_id, claim, status` (it is passed `st, s, project_id, run_id, confidence, source_ids, notes` when the signature has
  them; return value with `.id` or a string id); otherwise it writes `WorkFinding` directly with `wp:<profile_id>:content` encryption.
* Encryption: `wk_sources.snippet_enc`, run-cache values and findings use purpose `wp:<profile_id>:content` (not the org purpose).

## Tests and evidence (run on Aurora, Python 3.14, `/mnt/storage/semechka-work-dev/research`)
```
PYTHONPATH=. nice -n 10 ~/work/semechka-h3refs/.venv/bin/python -m pytest -q tests/test_work2_research.py   ->  90 passed in 8.6 s
```
Covers: envelope + taint + neutralisation, ledger dedupe/numbering/scope/encryption, cache replay across contexts, robots (states, crawl-delay,
skipped rows), 30 private/odd address forms refused before any request, redirect to private address, limiter (burst, refill, min interval),
arXiv/Crossref/OpenAlex/S2 normalisers on hand-written payloads (incl. DTD refusal), academic end-to-end with 429/unparseable providers,
PDF by URL and workspace path, findings, cross_reference, compile_report validation, browser risk flags (20 cases), session lifecycle,
lost session, private landing, prompts. Fakes: FakeResearch (ResearchClient) and FakeExec (browser/open_session/read_file only).

Real API check (`scripts/check_research_apis.py`, from Aurora, plain httpx, 2026-11-30, 3-4 requests):
* arXiv: HTTP 200, 3 records parsed (title, authors, year, venue/journal_ref, DOI when present, abstract, pdf url).
* Crossref: HTTP 200, 3 records parsed (DOI, authors, year, abstract JATS stripped).
* OpenAlex: first request HTTP 429 ("Anonymous search is temporarily rate-limited ... use a free API key", retry-after 12 s); after 15 s HTTP 200,
  3 records parsed (id, DOI, year, venue, abstract rebuilt from the inverted index, cited_by). So OpenAlex anonymous access can be throttled:
  the tool reports `rate_limited` for that provider and still answers from the others.

## Known limitations (honest)
* Not verified against the real workhost (it does not exist yet in this branch): response shapes follow PLAN 5.2 and the notes above.
* `read_pdf` with a workspace path parses with pypdf inside the Semechka process (50 MB / 400 page caps), not inside a container; URL PDFs are
  parsed by the research container. No OCR: scanned pages come back empty with an explicit note.
* robots.txt and rate limits are enforced per process in memory (a restart forgets the cache and the buckets); several Semechka instances do not
  share them.
* The injection detector is a pattern list: it flags common phrasing, it cannot catch everything. The structural defence (envelope, no authority
  from tool results, engine-side escalation on taint) is what carries the weight.
* `cross_reference` is lexical; paraphrases with different words are missed, and a sentence with the same words is not proof.
* No per-run search/fetch/byte budgets, no audit-log line per outbound request (engine/audit concern).
* Browser tools were exercised only against a fake ExecBackend; real Chromium behaviour (selectors, text extraction) is the workhost's.
* Semantic Scholar is skipped unless the engine supplies both key and a header-capable getter.
