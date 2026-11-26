# Quality, aspect ratio and Enhance to 2K (0.13.0; videos only since 0.21.0)

> **Since 0.21.0 this applies to videos only.** Pictures have their own pipeline (`docs/IMAGES_PIPELINE.md`): a picture is made at a size the model makes and stored as returned; a picture request that names
> `quality`, `aspect` or `enhance_2k` is refused. The rest of this page describes the video pipeline (the picture cases below are history).

Every video screen (Videos, the chat composer's Video mode, OpenJutsu Studio, Work Mode's video tool) asks for the same two things:

| Aspect ratio | 768p | 1080p | Enhance to 2K |
|---|---|---|---|
| 16:9 Landscape (default) | 1366×768 | 1920×1080 (default) | 2560×1440 |
| 9:16 Portrait | 768×1366 | 1080×1920 | 1440×2560 |
| 4:3 Classic | 1024×768 | 1440×1080 | 1920×1440 |
| 1:1 Square | 768×768 | 1080×1080 | 1440×1440 |

Request fields (`POST /api/media/jobs`, chat `media`, Work tools): `quality` (`768p`|`1080p`), `aspect` (`16:9`|`9:16`|`4:3`|`1:1`), `enhance_2k` (bool). Naming either one turns the
mode on (the other takes its default); naming neither keeps the older behaviour (explicit `width`/`height`, or the model's own default), so scripts keep working.

## Where the logic lives (one copy)

* `backend/semechka/media_res.py` – the tables above, the **capability model** and the planner. A model's capability is read from the limits the ENGINE published
  (`limits.resolutions` for video and fixed-shape pictures, `min_side/max_side/multiple` for free-size pictures, `size_policy: source_shape` for edit models); there is no
  per-model list to maintain, so a newly added model gets the controls and an honest plan automatically. `plan()` gives, for one model and one choice: the size the model is asked
  for (`native`), how it becomes the asked-for size (`exact` | `trim` | `fit` | `down` | `up_plain` | `up_ai`), and a plain sentence. A shape the model cannot make within 4 % is
  refused with the reason (and greyed out in the list), never replaced by another shape. `finish_plan()` redoes the decision from the REAL file after generation.
* `backend/semechka/media_post.py` – the pipeline after the engine: ffprobe the real file → one AI enlargement pass when the file must be enlarged by more than 15 % (video) / 20 %
  (pictures) → fit every output to its exact size (Lanczos, scale-to-cover then trim a sliver; never stretches) → validate with ffprobe (exact size, same frame rate and length, sound present) → store.
  The original is always kept. Outputs are assets of the same job with `params.res.variant` = `final` (the size asked for), `enhanced_2k`, `original`.
* `/api/media/options` publishes `resolution` (the lists, defaults, target sizes) and, per model, a table of every quality × aspect (± 2K) plan. The page computes nothing.
* Web: `web/src/lib/components/media/ResolutionPicker.svelte` (Quality, Aspect ratio, "Enhance to 2K", one honest sentence) and `web/src/lib/media/resolution.ts`.

## Native versus enlarged

"Native" is claimed only when the model's own output already has the asked-for size, or differs by a trimmed sliver or a rounding of under 3 %. Anything else says what was done in
the job card and on every file ("Made at 1056×608, then enlarged with SeedVR2 AI upscaling", "… resized (no new detail)"). With no AI upscaler available the size is still made, by
ordinary resizing, labelled as such; the 2K copy is then skipped (it would be a lie). The AI step for video is the engine's SeedVR2 profile `opensfield-video-upscale` with a `scale`
multiplier; for pictures OpenSfield's narrow upscale API (SeedVR2). One pass covers both the asked-for size and the 2K size.

## A picture the person supplies (reference, first frame)

`media_post.fit_source` brings it to the asked shape before the model sees it: a difference that loses ≤ 30 % of the picture is trimmed (centred); a larger one keeps the whole
picture and extends the canvas with a blurred copy of its own edges. Never stretched. Recorded in `params.res.source_fit`.

## GPU and failures

* Nothing runs in parallel: one enhancement at a time per Semechka server, queued; the engine queues across servers and its memory gate waits (up to 15 min) instead of overloading the GPU.
  Semechka never loads or unloads models itself and never touches another session's jobs; the engine frees idle models on its own timer.
* Speed (measured on the Spark, 2026-11-17): a 2.3 s clip's AI pass takes about 1.8 min for 1080p and 3 min for 1080p + 2K, a 5 s clip about 4 min (2.7-3.4× faster than
  0.13.0 as first released). The engine reserves the memory each enhancement really needs (about 38 GB plus the clip's frames) and waits for it rather than squeezing in beside
  another model. Details, quality measurements and rollback: `docs/UPSCALE_PERFORMANCE.md`.
* Progress is the engine's own (queue position, ComfyUI step progress), shown as `job.stage` (`generating` → `enhancing` → `finalizing` → `complete`) and `progress_text`.
* Cancel during the enhancement cancels the engine job and completes the job with the original. A failed enhancement still produces the asked-for size by resizing (labelled), skips 2K, records
  `params.res.post.warnings`. If nothing can be produced the job completes with the original and the reason. The state is kept in the job's encrypted parameters, so a restart resumes the
  enhancement (twice at most) and then gives up with the original kept.

## Tests

`backend/tests/test_media_res.py` (planner on the engine's real captured limits; the whole pipeline with real ffmpeg: H3-shaped landscape/portrait 1080p, 768p, 4:3, square, 2K, AI failure,
cancel, restart, source fitting). Real-GPU runs on the Spark are recorded in `docs/RESOLUTION_EVIDENCE.md`.
