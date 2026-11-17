# One conversation, one composer (0.13.1)

Web interface only: no backend, API or schema (11) change. Rollback is reinstalling the 0.13.0 wheel.

## What the person sees
- **Chat** is the only conversation page and has the only composer. The `+` adds pictures, videos and files (device or Library). A switch inside the composer
  (**Text | Picture | Video**) says what the next message makes; Picture and Video bring their existing controls (Quality, Aspect ratio, Enhance to 2K, length,
  model, iPhone Photo, editing-profile settings). What is made appears in the same thread with the job's own progress, preview, Download and *Use as source*.
- **Chat | Work** sits above every conversation. Work is the existing Goose agent pane (`/api/work/goose`: its own model, approval mode, files, sandbox).
  Both panes stay mounted, so switching drops no draft, attachment, running reply or agent.
- **Experiments** is the second main place. It lists Picture studio (Imajutsu), Upscale, iPhone Photo, Advanced image and video, the video editor
  (OpenJutsu), REA, and any audio, picture-tool or 3D tools the server offers, plus the two full-screen pages Images and Videos. Pictures, videos and
  Work Mode are not experiments. `/experimental/studio` (the old Conversation studio) opens the same conversation in Chat.
- A picture chosen in the Library opens in the Chat composer as the source of the next picture or video; a video goes to the video editor.

## What was restored, what was reused
The composer is the one the Conversation studio kept (`ChatView` + `Composer`, `MediaStudio` untouched); 0.13.1 removes the text-only restriction that
commits 78edd65, aa5ca77 and feaf1ea (2026-11-10) introduced and the Images/Videos primary tabs. No service was changed. The composer's text option is called
*Text* (not *Chat*) so the page has one "Chat" and one "Work".

## Reasoning
- Source: provider streams only. llama.cpp / OpenAI-compatible `reasoning_content` or `reasoning`, Ollama `thinking`, Sarness `reasoning` deltas
  (`adapters/*`, SSE `delta.reasoning`, and `done.reasoning`). Verified on the real Spark router (a reasoning model streams the two fields separately; no
  `<think>` tags reach the answer). The app never writes, summarises or infers reasoning.
- Not stored: `messages` keep only the answer (`routers/chat._finish`), so the trace is held by the tab (`Thread.thoughts`) while the conversation is open and
  is not in reloads, exports, the admin explorer or search. No-save conversations keep it only in the tab. Making it durable would need an encrypted table
  with its own retention and deletion rules; that was not done.
- Display: `components/chat/Thinking.svelte`: italic, muted, compact preview of the latest lines (a CSS height, so wrapped lines count), **Read more** /
  **Show less**, follows the newest line until the reader scrolls away, updates at most once per frame. Used for live replies, finished replies and the Work
  timeline.

## Tests
`web/e2e_media/unified.spec.ts` (real Chrome, real server, engine double; `POST /__control/chat_reply` queues a reply with a reasoning stream), plus the
existing media, chat-attachment and web specs updated for the new routes and wording. The Work half of the switching tests uses a stubbed ready session; the
live agent is exercised on the instances (see the release record).
