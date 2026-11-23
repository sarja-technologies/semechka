# Semechka Phase 2 — handover (paused 2026-11-23 22:45 AEDT)

Status: **paused, not finished.** Code is built and deployed (0.20.0); the real acceptance tests (A–H) have **not** passed.
Nothing below has been verified beyond what is stated as verified.

## What exists (verified)
- `semechka 0.20.0` (branch `feature/h3-video-ux`), deployed to Spark staging/salted/roasted. `pytest` (9 tests) passed at deploy time.
- MCP server (`mcp/`, package `semechka_mcp`): remote Streamable HTTP on `https://192.168.20.193:8795/mcp` (`semechka-mcp.service`) and a local STDIO bridge (`semechka-mcp`, installed with `uv tool`). 18 tools listed over HTTPS.
- Hermes, Claude Code, Antigravity and Codex each discovered the tools and called `semechka_get_capabilities` / `semechka_list_models`.
- A read-only token was refused (403) on `semechka_generate_video`.
- 4B film planner produced a 6-shot, 60 s plan (`semechka_plan_film`).
- Fix: SQLite "database is locked" during planning (commit before the LLM call, `routers/film.py`).

## NOT done (exact remaining work)
| Item | State |
|---|---|
| Test A — 5 s H3 via MCP, ffprobe | FAILED twice (memory gate, see below). Re-run first. |
| Test B — 3-video batch | not run |
| Test C — 30 s multi-shot film | not run |
| Test D — 60 s film, 1080p/60 FPS, ffprobe, A/V sync | not run |
| Test E — real job submit/retrieve through each of the 4 agents | only discovery/capabilities verified; no job through each |
| Test F — autonomous multi-video production | not run |
| Test G — restart recovery mid-production | not run |
| Test H — Phase 1 regression (4–15 s, reference modes) | not run |
| Phase 2 UI validation (plan review, agent-labelled History, film card) | not verified in a browser |
| Docs: install guides (Linux/macOS/Windows), sample configs, acceptance report, rollback notes | `mcp/README.md` only |
| Visual continuity check of film shots | not done |

## Known issues
1. **Memory gate (was the blocker).** H3 needs ~66 GB free after a 6 GB reserve (`OPENSFIELD_MEM_RESERVE_GB=6`, wait 900 s). Test A saw 50 GB then 58 GB free because the Qwen LLMs were resident. **Resolved for now** by unloading all models (see state below).
2. **Retry drops duration.** `semechka_retry_job` on `mj_4c66298391504945919427c2` produced `mj_23868f5732d4472f904667c3` with `resolved_settings.seconds = null` (original: 5.0). Fix before relying on retry.
3. **SSH.** Use `ssh -o IdentitiesOnly=yes -i ~/.ssh/semechka_spark fylume@192.168.20.193`. The `Host spark` alias in `~/.ssh/config.semechka` is not included by `~/.ssh/config` (add `Include config.semechka`). `dembele@192.168.20.193` is rejected — wrong user.
4. Engine log noise: occasional "Exception in ASGI application" on the media engine when unloading while busy (not fatal).
5. Engine auth token (port 8780) differs from the MCP token; not located.

## Spark state at pause
- Unloaded by stopping `spark-llm.service` (llama.cpp router, port 8080). It is **stopped but still enabled**; configs (`~/spark-llm/models.ini`, keys, weights) untouched. Router had resident: Qwen 27B (+draft), qwen3-4b-instruct-2507, qwen3-embedding-0.6b.
- Memory after: ~113.6 GiB available of 124.6 GiB; no `llama-server` processes; GPU holds only ComfyUI's 423 MiB context.
- Still running: spark-control (8830), semechka staging/salted/roasted (8790/8788/8787), media engine (8780), ComfyUI (8190), semechka-mcp (8795), yaob services, ollama server (idle, no model), job `minecraft-gpt-oss` (untouched).
- Queue: empty (0 active, 0 pending). Two failed H3 jobs only.
- Clients of the LLM router (Semechka chat/planner, Yaob, Hermes) will get connection errors until it is started.

## Resume
1. Start the LLMs when you want them: `ssh ... 'systemctl --user start spark-llm.service'` (models lazy-load on first request, `--models-max 3`).
2. Before an H3 run, check `free -g` shows >= ~72 GB available (66 + 6 reserve).
3. Re-run Test A through MCP (`semechka_generate_video`, minimax-h3, 5 s, 60 FPS, 1080p), then B → H in order.
4. Fix the retry-duration bug first if testing retry (Test E/F).
5. Planner needs the router (4B model) — start `spark-llm` for film planning, then free memory again for generation (the 27B model alone uses ~30 GB GPU).
