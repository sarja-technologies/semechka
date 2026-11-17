# Video upscaling on the DGX Spark: performance (0.13.0)

The AI step of "1080p" and "Enhance to 2K" for video is SeedVR2 (3B, int8) in the media engine's ComfyUI (`opensfield-video-upscale` profile, OpenSfield feature
`video.upscale`). This page records what was slow, what was tried, what was measured and what now runs. Every number below was measured on the Spark (GB10, 2026-11-17);
nothing is estimated. Engine side: OpenSfield branch `feature/upscale-perf` (`ops/comfy_node/opensfield_ops/__init__.py`, `app/semechka_catalog.py`, `app/semechka_engine.py`,
`app/runner.py`, `app/gate.py`, `features/video.upscale/workflow_*.json`). Semechka itself is unchanged: same controls (Quality 768p/1080p, Aspect, Enhance to 2K), same pipeline.

## Result

Same clips, same scale, same machine, one job at a time, warm (weights are memory-mapped; a cold first run measured the same within 1-3 %: 289.0 s vs 288.6 s before, 118.3 s vs
114.8 s after). "Before" is the production graph as deployed (512 px VAE tiles, stock ComfyUI SeedVR2 cache policy, no colour correction).

| Clip (56 frames, 2.33 s, 24 fps, AAC) | Output (AI master) | Before | After | Speed-up | Frames/s before → after |
|---|---|---|---|---|---|
| A: OpenJutsu output, face, 1376×768 → 1080p (×1.45) | ~1996×1114 | 288.6 s | 106.1 s | **2.72×** | 0.19 → 0.53 |
| A → 1080p **and** 2K (one pass, ×1.90) | ~2614×1458 | 545.9 s | 179.7 s | **3.04×** | 0.10 → 0.31 |
| B: H3, neon street at night (motion), ×1.45 | ~1996×1114 | 309.9 s | 107.0 s | **2.90×** | 0.18 → 0.52 |
| C: H3, folded paper (fine texture, difficult), ×1.45 | ~1996×1114 | 310.2 s | 106.9 s | **2.90×** | 0.18 → 0.52 |
| D: H3 portrait 608×1056 → 1080×1920 (×1.80) | ~1094×1900 | 334.2 s | 98.3 s | **3.40×** | 0.17 → 0.57 |

Where the time goes (clip A, 1080p): before, VAE encode 78 s + DiT 15 s + VAE decode 191 s (the VAE was 93 % of the job, GPU 72 % busy at 51 W); after, VAE encode 23 s +
DiT 14 s + VAE decode 57 s + colour correction ~7 s + save 2 s (GPU 81-89 % busy at 67 W). The real end-to-end runs through Semechka are in "Staging end-to-end" below.

## The bottleneck

ComfyUI's SeedVR2 VAE (`comfy/ldm/seedvr/vae.py`, ComfyUI v0.44.2) runs a causal 3D VAE one temporal slice at a time and carries causal caches between slices. It was written
for discrete 24-32 GB cards: every large cache tail is int8-packed ("ConvRot", lossy) and parked in pinned host memory, then copied back with stream synchronisations. On the GB10
the "host" is the same unified DRAM as the GPU (`torch.cuda.get_device_properties(0).is_integrated == 1`), so the parking moves bytes inside one pool and stalls the GPU.
Microbenchmark, one 17-frame decode at 1996×1114: stock 133-139 s; without the parking 23.2 s; without the parking and without the packing 20.8-21.0 s, and that output is identical to
an unpacked fp16 reference (81 dB), where stock differs from it (70.9 dB, max error 0.05).

## What now runs

1. **Unified-memory cache policy** (node pack `opensfield_ops`, applied when ComfyUI starts, only on a GPU that reports integrated memory): no host parking, no int8 packing.
   Exact, and the largest gain (VAE ~3×). `OPENSFIELD_SEEDVR2_VAE=stock` restores ComfyUI's behaviour.
2. **VAE tile size from the output size** (engine `upscale_controls`): an output that fits 2048 px and 2.4 MP (every 1080p master, landscape or portrait) is one tile; larger
   (the 2K master) uses 1536 px tiles. 512 px tiles with 128 px overlap compute each pixel ~1.8 times and cost 177 s vs 118 s with the policy on. 2K untiled was no faster than 1536 px
   tiles (204 s vs 205 s) and needed ~20 GB more memory, so 2K stays tiled.
3. **Colour correction "lab"** in the graph's SeedVR2 post-processing (ComfyUI's own default; the template shipped "none"). It keeps the AI detail and takes brightness and
   colour from the source frame, which removes a 4-frame brightness pulse that SeedVR2's VAE adds (present before too, stronger with large tiles). Cost ~7 s.
4. **fp16 accumulation for the SeedVR2 VAE only** (scoped around each VAE slice and restored, so H3, Wan, LTX and the image models are unaffected): VAE ~20 % faster.
   Against fp32 accumulation the worst single frame is 39.4 dB PSNR (no outliers, no overflow on any clip or at 2K); temporal and colour measures unchanged.
   `OPENSFIELD_SEEDVR2_VAE_FP16ACC=0` turns it off.
5. **Memory reserved per job from its output size**: the engine's memory gate now waits for 38 GB + the clip's frame buffers (measured lowest MemAvailable during the job: 32 GB below
   idle for a 1080p master, 36.5 GB for 2K; it was 16 GB flat before, which the old, slower path did not exceed). The job waits for memory instead of starving H3 or the chat models.

## Quality (same clips, before vs after; measured against the source clip)

| Measure (lower = calmer / closer to source) | A 1080p | A 2K | B | C | D portrait |
|---|---|---|---|---|---|
| Brightness pulse frame to frame, whole frame (luma levels) | 1.24 → 0.05 | 1.15 → 0.04 | 0.76 → 0.05 | 0.83 → 0.04 | 0.90 → 0.03 |
| Same, 4×4 regions | 1.35 → 0.10 | 1.26 → 0.10 | 0.83 → 0.08 | 0.92 → 0.08 | 0.92 → 0.05 |
| Mean colour offset vs source (luma) | +3.4 → −1.7 | +2.8 → −1.7 | −3.1 → −0.9 | −3.1 → −1.1 | −2.6 → −1.1 |
| Sharpness vs source (×) | 1.33 → 1.37 | 1.31 → 1.32 | 1.50 → 1.57 | 1.41 → 1.51 | 1.99 → 2.06 |

* Faces (A, frames 10/30/40, 2K and 1080p crops side by side): same skin texture and hair strands, no waxiness; skin tone is now closer to the source (before: redder cheeks and lips).
* Fine texture and motion (C, four consecutive frames of the paper folds): texture, specks and folds are stable frame to frame in both; after is slightly crisper on the fold edges.
  The high-frequency frame-to-frame change is ~8 % higher after (B, C), which follows the higher sharpness; nothing appears or disappears between frames.
* Same geometry, frame count, frame rate, length and AAC sound as before (ffprobe on every output). The AI master can be 2-4 px wider than before (SeedVR2 post-processing alignment);
  Semechka fits it to the exact 1920×1080 / 2560×1440 as before.
* Whole-clip SSIM after vs before: 0.958-0.977 (A 0.974, A 2K 0.977, B 0.958, C 0.960, D 0.965). Without the colour correction it is 0.982-0.985, so most of the difference is the
  removed pulse and colour shift; the measures above say which way it went.

## Tested and not used

| Option | Result on the Spark |
|---|---|
| Untiled VAE, stock cache policy | 271 s (−6 %); GPU only 49 % busy: the bottleneck was the cache parking, not the tiles |
| cuDNN benchmark | 254 s with untiled + fp16 accumulation, stock policy; with the new policy the decode got slower (28.6 s vs 21 s microbench) |
| Keep int8 packing, drop only the parking | 127.9 s vs 114.8 s, and lossy |
| 1024 px tiles, stock cache policy | 259 s (−10 %) |
| Colour correction "wavelet" / "adain" | wavelet same quality as lab but +16 s; adain +2 s but leaves regional pulsing (0.66) and softens detail |
| Real-ESRGAN x4plus (BSD-3, installed) then downscale | 435.5 s for clip A, slower than SeedVR2 after this work (frame-by-frame GAN, no temporal model); the file save also failed (odd width 1995 for libx264), so it was not compared visually |
| torch.compile / Inductor | not possible on this host: Triton needs `Python.h` to build its launcher and the system Python headers are not installed; the DiT is 13 % of the job, so the ceiling is small |
| FlashAttention / SageAttention / xformers | not installed for this torch (2.14.1+cu130, aarch64, SM 12.1) and no wheel exists for it; building one needs the missing headers and an untested SM 12.1 kernel. Attention is inside the 14 s DiT step |
| FP8 / GGUF / SeedVR2 7B | only `seedvr2_3b_int8_convrot` (3.46 GB) is installed; the DiT is 14 s of 106 s, so a faster DiT format gains at most a few seconds, and 7B would be slower. Not downloaded |
| SeedVR2 1.4B (distilled) | image-only, with a smaller VAE that softens output: rejected for video |
| FlashVSR, RealBasicVSR, BasicVSR++ | fixed ×4 (we need ×1.45-×1.9), extra CUDA kernels or mmcv not built for SM 12.1, weight licences unclear; not installed |

## Versions, checkpoints, licences

ComfyUI v0.44.2 (e6515b1), torch 2.14.1+cu130 (cuDNN 9.24), triton 3.8.0, comfy-kitchen 0.2.40, NVIDIA driver 580.178.04, GB10 (SM 12.1, 121.7 GB unified).
Checkpoints unchanged: `diffusion_models/seedvr2_3b_int8_convrot.safetensors` (3,458,259,704 B), `vae/seedvr2_ema_vae_fp16.safetensors` (501,324,814 B) - SeedVR2 (ByteDance Seed,
Apache-2.0). No dependency was added, upgraded or removed; no model was downloaded or deleted.

## Limits

* The policy needs ~38 GB of working memory plus the frame buffers while a job runs (before: ~10 GB). On a busy Spark the job waits in the engine's memory gate (up to 15 min) instead of
  running beside H3; it never unloads another application's models.
* A clip longer than 64 frames (2.7 s at 24 fps) is longer than the graph's temporal window: the VAE then works in overlapping 64-frame windows, as before (see the 5 s run below).
* Settings that change the result are fixed per output size; there is no user-facing speed/quality switch (none was asked for).

## Rollback

* Behaviour only, no redeploy: set `OPENSFIELD_SEEDVR2_VAE=stock` (and/or `OPENSFIELD_SEEDVR2_VAE_FP16ACC=0`) in `~/opensfield/config/opensfield.env` and restart `opensfield-comfyui` when
  it is idle.
* Everything: `git -C ~/opensfield/app checkout <previous commit>` (recorded in the deploy notes), copy `ops/comfy_node/opensfield_ops` back to `~/opensfield/node-packs/opensfield_ops`,
  restart `semechka-media-engine` and `opensfield-comfyui` when idle.

## Staging end-to-end

(filled in from the runs below)
