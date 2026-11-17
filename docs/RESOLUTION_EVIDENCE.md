# Quality / aspect ratio / Enhance to 2K: real runs on the Spark (2026-11-16)

Through a running Semechka 0.13.0 (staging, port 8790) against the live media engine (OpenSfield, `127.0.0.1:8780`, H3 "Full (768p)" tier and SeedVR2 `scale` input from
OpenSfield branch `feature/resolution-upscale`), driven by `scripts/spark/res_live.py` and `scripts/spark/oj_live.py` (public API only). Every result file was downloaded through the
API and measured with ffprobe; a frame of the H3 results was extracted and looked at (clean, correct geometry, nothing stretched; same-region crops of original / 1080p / 2K show
the AI result is smoother and keeps the same shapes). A staging catalogue that predates the engine upgrade was refreshed with `scripts/spark/migrate_media_to_engine.py` (the engine's
new H3 sizes and the video upscaler's `scale` are only known to Semechka after that refresh).

| Run | Model / path | Native result | Delivered | Method | Time | Sound / fps / length |
|---|---|---|---|---|---|---|
| H3 landscape, 1080p + Enhance to 2K | MiniMax H3, 2 s | 1376×768 (H3 "Full 768p", exact) | 1920×1080 and 2560×1440 from ONE SeedVR2 pass (×1.9) | `seedvr2` | 1354 s (incl. ~13 min waiting for GPU memory) | AAC kept, 24 fps, 2.333 s = original |
| H3 portrait 1080p | MiniMax H3, 2 s (catalogue before refresh: 608×1056) | 608×1056 | 1080×1920 | `seedvr2` (×2 fixed) | 716 s | kept, 24 fps, 2.333 s |
| OpenJutsu 1080p | `openjutsu-minimax-h3` swap via Studio, 3 s source | 1376×768 (processing preset 768) | 1920×1080 | `seedvr2` ×1.45 | 562 s | kept, 24 fps, 2.333 s |
| Square image 1080p | Z-Image Turbo | 1072×1072 | 1080×1080 | `lanczos` (3 % rounding, "fit") | 25 s | n/a |
| 4:3 image 1080p | Z-Image Turbo | 1440×1088 | 1440×1080 | trim (8 px sliver) | 12 s | n/a |

* An earlier landscape run on the stale catalogue could not do the 2K pass; the job still completed with the asked-for 1080p made by ordinary resizing (labelled `lanczos`, `up_plain`), no 2K copy, the original
  kept and the reason recorded: this exercised the failure path for real.
* Stages seen through the API: `generating` → `enhancing` ("Enhancing resolution", progress from the engine) → `complete`; the engine's memory gate held the job ("Waiting for memory: needs ~66 GB") until other
  tenants' idle chat models were unloaded, then it ran.
* The enhancement is slow on this hardware (SeedVR2 on GB10): about 5 to 10 minutes for a 2.3 s clip at 1080p, about 8 to 10 minutes more for the 2K size; a 5 s clip is roughly twice that.

## Native versus enlarged (after the engine upgrade)

| Model | 16:9 768p | 16:9 1080p |
|---|---|---|
| MiniMax H3 | native 1376×768 (trim to 1366) | 1376×768 → AI enlarged |
| Z-Image Turbo, FLUX.2 klein, Qwen-Image | ~native (rounding) | Z-Image: native 1920×1088 trimmed; klein/Qwen: AI or resize from their maximum (1536 / 1664 px) |
| LTX-2.3, Wan 2.2, HunyuanVideo | enlarged (largest 16:9 sizes 1152×672 / 1280×736 / 1248×704) | AI enlarged |
| Edit/inpaint models | follow the source picture (≈1 MP), then enlarged | AI enlarged |

## After the upscaling overhaul (2026-11-17)

The same staging Semechka 0.13.0 (port 8790), pointed for this test at a parallel media engine from OpenSfield branch `feature/upscale-perf` (127.0.0.1:8781, its own ComfyUI
under `spark-run`, production models; `scripts/spark/backend_url.py` moves only staging's "Spark media engine" row and back). Roasted and Salted stayed on the shared engine during
the test. `scripts/spark/res_live.py` (public API only), every file downloaded and measured with ffprobe: **26/26 checks passed** (report `~/res-live-report-1794872837.json` on the Spark).
What changed and why: `docs/UPSCALE_PERFORMANCE.md`.

| Run | Native result | Delivered | Whole job | of which SeedVR2 (ComfyUI) | Sound / fps / length | Lowest MemAvailable |
|---|---|---|---|---|---|---|
| H3 landscape, 1080p + Enhance to 2K, 2 s | 1376×768 | 1920×1080 and 2560×1440 from one ×1.9 pass | 359 s | 185.6 s | AAC kept, 24 fps, 2.333 s | 41.8 GiB |
| H3 landscape 1080p, 5 s, a person on a street | 1376×768, 124 frames | 1920×1080 | 667 s (H3 417.6 s) | 238.4 s | kept, 24 fps, 5.167 s | 39.7 GiB |
| H3 portrait 1080p, 2 s, a person | 768×1376 | 1080×1920 | 278 s | 107.5 s | kept, 24 fps, 2.333 s | 41.0 GiB |
| Square image 1080p (Z-Image Turbo) | 1072×1072 | 1080×1080 | 24 s | none (3 % resize, "fit") | n/a | 69.5 GiB |
| OpenJutsu 1080p (`scripts/spark/oj_live.py`, subject replacement of the person in the 5 s clip, experimental switch on) | 1376×768 | 1920×1080 | 780 s (OpenJutsu 534.9 s) | 234.3 s | kept, 24 fps, 5.167 s | n/a |

* For comparison, the 2026-11-16 runs above spent 5 to 10 minutes in the enhancement of a 2.3 s clip at 1080p and 8 to 10 more for 2K; the 1080p + 2K enhancement is now 3.1 minutes.
* Looked at: the 5 s result's face at full size next to the original enlarged with plain Lanczos: real skin texture, eyes, brows and hair strands, no waxy smoothing, colours of the original.
