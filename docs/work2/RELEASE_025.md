# Semechka 0.25.0 — Personalisation, Navigation & Interface Refinement

**Release 0.25.0** builds directly on the Semechka Work 0.24.0 overhaul (`71ba1cc`) with account-level policy-enforced personalisation, a universal `Ctrl + Space` Spotlight command centre, a rebuilt left sidebar, unified Chat + Work project workspaces and conversation moves, simplified model selection, unified accessible menus/popovers, modernised SVG iconography, and a downgrade schema fix.

## 1. Account Personalisation & Admin Policy Enforcement

- **Settings Registry (`backend/semechka/settings_reg.py`)**:
  - Extended `nav.home` choices with `"work"`.
  - Added deployment/role/team admin allow-policy gates (`merge="false_wins"`): `theme.user_accent`, `theme.user_background`, `theme.user_background_image`, `theme.user_typography`, `nav.user_home`, `models.user_defaults`, `work2.user_defaults`, and `work2.max_research_depth` (`quick < standard < deep`).
- **Contrast & Preset Safety (`backend/semechka/theme_svc.py`, `web/src/lib/theme/personalise.ts`)**:
  - Added `validate_user_personalisation_colors()` enforcing normalised `#RRGGBB` values (no CSS injection) and WCAG 2.2 AA contrast ratios across active variants (`light`, `dark`, `graphite`, `custom`, and both variants under `system`).
  - Shipped non-purple curated accent swatches (`ACCENT_SWATCHES`) and subtle non-gradient background presets (`BG_PRESETS`: `paper-warm`, `slate-mist`, `sage-linen`, `sand-grain`, `technical-grid`, `dot-matrix`), plus semantic `user-msg-fg` token synced identically between `backend/semechka/theme/tokens.json` and `web/src/lib/theme/tokens.json`.
- **Account API & Live Client Application (`backend/semechka/routers/me.py`, `web/src/lib/session.svelte.ts`, `web/src/routes/(app)/account/+page.svelte`)**:
  - Extended `PATCH /api/me` (`PrefsIn`), explicit `null` per-field clearing, `POST /api/me/prefs/reset` / `DELETE /api/me/prefs`, and `ui_config["personalisation"]` (`policies`, `resolved`, `presets`).
  - Added private custom chat background uploads (`POST /api/me/backgrounds`, 2 MB PNG/WebP/JPEG magic-byte validation, served owner-only at `GET /api/me/backgrounds/{uid}/{name}`) with readability scrim control (`--chat-bg-scrim`).
  - Enforced policies both on mutation (`403 policy_restricted`) and dynamically at read/execution (`work/gate.py`, `work/settings.py`, `work/runs.py`, `work/runner.py`, `routers/work_v2.py`, `routers/chat.py`).
  - Live CSS & root attribute updates (`data-reduced-motion`, `data-align`, `data-density`, `data-assistant-style`, `data-chat-bg`, `--accent`, `--link`, `--user-msg-bg`, `--user-msg-fg`, `--assistant-msg-bg`, `--bg`, `--sidebar-bg`, `--font-size`, `--msg-w`) apply immediately without reloading the page.

## 2. Universal `Ctrl + Space` Command Centre (`Palette.svelte`, `palette.svelte.ts`)

- Fixed plural/singular `/api/search` hit kind filtering, added the `Knowledge` filter pill, split `Chats` vs `Work`, used canonical `/work/c/<cid>` & `/work/p/<pid>` hrefs, and mapped artifact icons accurately.
- Added fuzzy + token-order matching, per-user recent actions, policy lock indicators, and direct inline controls inside Spotlight (no page reload or forced redirect) for: `theme`, `accent_color`, `chat_bg`, `message_colors`, `layout_typography`, `default_model`, `default_permission_mode`, `default_reasoning`, `default_research_depth`, `plugins`, `notifications`, `shortcuts`, and `reset_prefs`.

## 3. Left Sidebar, Unified Projects & Navigation Fixes

- **Left Sidebar (`UnifiedSidebar.svelte`)**: Semechka header + Search + Collapse, `New chat` / `New work`, `Pinned` projects & conversations, compact `Projects` rows (`folder` icons + `Show more` + drop targets linking to `/work/p/<pid>`), and collapsible `Recents` header with mode/text filter & clean iconless conversation rows with inline rename, `Move to project`, and HTML5 drag-and-drop.
- **Unified Project Workspace (`work/p/[pid]/+page.svelte`, `chat.py`, `work/profiles.py`, `work_v2_profiles.py`)**:
  - Additive unversioned tables `wp_project_meta` (project pinning) and `chat_conversation_projects` (Chat conversations in Work projects) registered in `WORK2_TABLES`.
  - Users can create both **Chat** and **Work** conversations inside any project, search across both + files/artifacts/knowledge (`GET /api/work/v2/projects/{prj}/search`), view workspace files & inline artifact previews, edit project instructions, and move Chat or Work conversations into, between, or out of projects while preserving messages, runs, sources, and artifacts (with `409 busy` guard during active runs).
  - Canonicalized `/work?c=<cid>` -> `/work/c/<cid>` and added `idempotency_key` deduplication on conversation creation.

## 4. Model Chooser, Accessible Menus & Iconography

- Simplified inline `ModelChooser.svelte`, `ModelPicker.svelte`, and `EffortPopover.svelte` to surface clean accessible model lists + optional toggled details + honest effort controls (without redundant disclaimers), keeping multi-role subagent routing in Project/Profile/Account settings.
- Added shared keyboard-accessible UI primitives (`Popover.svelte`, `Menu.svelte`, `Select.svelte`) and rebuilt `PluginsPopover.svelte` (interactive search/academic/image toggles & non-destructive skill insertion) and `FilesMenu.svelte`.
- Standardised `Icon.svelte` (124 icons on a unified `24×24`, `1.75` stroke grid), `AgentIcon.svelte`, `ModelIcon.svelte`, `format.ts`, and documented conventions in [`docs/ICONOGRAPHY.md`](../ICONOGRAPHY.md).

## 5. Downgrade Schema Regression Investigation & Fix (`film_productions` & `film_nodes`)

- **Symptom**: `backend/tests/test_upgrade_020.py::test_downgrade_restores_the_020_schema_and_values` failed because downgrading the schema back to version `1` (`0.2.0`) left 33 tables instead of the 31 expected `0.2.0` tables—specifically `film_nodes` and `film_productions` remained.
- **Root Cause**: `backend/semechka/models_film.py` defines `film_productions` and `film_nodes` (created automatically by `Base.metadata.create_all` during `AppState.build`), which were neither dropped in any versioned `MIGRATIONS[v].down` step nor listed in `UNVERSIONED_TABLES` (`backend/semechka/migrations.py`).
- **Fix**: Added `"film_nodes"` before `"film_productions"` (child before parent due to FK `ON DELETE CASCADE`) alongside `"wp_project_meta"` and `"chat_conversation_projects"` (via `WORK2_TABLES`) in `UNVERSIONED_TABLES`. Verified `test_upgrade_020.py` and `test_migrations.py` pass cleanly.
