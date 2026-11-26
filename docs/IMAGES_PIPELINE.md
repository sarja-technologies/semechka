# Pictures and videos are separate pipelines (0.21.0)

A picture is made by one model, at one size that model really makes, and is stored **exactly as the engine returned it**. Nothing runs after the model unless the person starts it
themselves on the finished picture. Videos keep their own settings and post-processing (`docs/RESOLUTION.md`, `docs/UPSCALE_PERFORMANCE.md`).

## What a picture request contains

`POST /api/media/image-jobs` (or `POST /api/media/jobs` with `"kind": "image"`, the same call):

| Field | Notes |
|---|---|
| `model_id`, `prompt` | required |
| `width`, `height` | a size the model makes (`/api/media/options?kind=image` -> `models[].image.sizes`); omitted for edit models that follow the picture they are given |
| `seed`, `negative_prompt`, `steps`, `guidance`, `scheduler`, `speed` | each accepted **only when the model publishes it** (`models[].image.controls`) |
| `source_id` | the picture to edit (edit-capable models) |
| `preset: "iphone_photo"`, `scenes` | the iPhone Photo preset (a prompt builder; its optional "phone finish" is a separate switch in Imajutsu, off by default) |
| `save`, `project_id`, `origin`, `enqueue`, `idempotency_key`, `priority`, `batch_id`, `depends_on_job_id` | as for every media job |

Refused with **422** and a sentence that says what to do instead (never ignored): `quality`, `aspect`, `enhance_2k`, `upscale`, `sharpen`, `restore`, `enhance` (post-processing), and
`seconds`, `frames`, `fps`, `output_fps`, `prompt_override`, `media_attachments` (video settings). The same rule holds for the chat composer's `media`, Work Mode's `generate_image`, films and the queue,
because they all go through `media_svc.validate_params`, which hands pictures to `media_image.validate_params`.

## What the server publishes

`/api/media/options?kind=image` has `resolution: null` (no quality tiers) and, for every picture model, `image`:

* `sizes.policy`: `list` (exactly the sizes the engine listed), `range` (any size inside a side range, offered as shapes at a standard and a larger pixel budget, plus free width/height in Experiments),
  `source` (an edit model keeps the shape of its picture; no size is sent), or `none`.
* `sizes.sizes[]`: `{w, h, ratio, name, tier}`; every entry is a size the model is asked for directly.
* `controls`: `negative_prompt`, `seed`, `steps` (range), `guidance` (range), `speed` (Fast/Quality), `schedulers`, and their defaults.

The pages draw only what is published: a model without a negative prompt shows no negative field, a model without a step range shows no steps, and so on.

## What does not happen to a picture

* no quality tier, aspect-ratio crop, "2K copy" or AI/Lanczos enlargement (`media_post` only takes video jobs; a picture job never has a `params.res`),
* no sharpening, restoration, face repair or other enhancement,
* no default negative prompt and no prompt rewriting (the words go to the engine as typed, so intentional blur, soft focus and noise are not fought),
* a starting picture is sent to the engine as stored (no trim, no extension).

Pictures made by earlier releases keep whatever they were made with (a `res` block, a 2K copy); the card still shows those variants. A picture job that was mid-way through a resolution stage when
this release was installed ends with the engine's own picture.

## Making a picture larger (separate, manual)

On a saved result: **Upscale** (the card) or Imajutsu's Upscale mode. The person chooses the method (plain scaling, or SeedVR2 / Real-ESRGAN where the Spark offers them) and the size; the result is a **new**
Library picture ("Scaled" / "Upscaled") and the original is untouched. Plain scaling is a Lanczos resize and nothing else: the light unsharp mask is a separate switch (`sharpen`, off by default).
`POST /api/imajutsu/assets/{id}/upscale {width, height, engine, sharpen}`; engines and their limits at `GET /api/imajutsu/upscale/engines`.

## Where the code is

| | |
|---|---|
| `backend/semechka/media_image.py` | validation, size options, controls, refusal of foreign fields |
| `backend/semechka/routers/media_image.py` | `POST /api/media/image-jobs`, shared by `/api/media/jobs` and batches of pictures |
| `backend/semechka/media_svc.py` | `validate_params` dispatches by kind; the video validator no longer has picture branches |
| `backend/semechka/media_post.py` | the post-processing stage: video only |
| `web/src/lib/media/image.ts`, `components/media/ImageStudio.svelte` | the Images screen (pure logic + view) |
| `web/src/lib/components/media/VideoStudio.svelte` | the Videos screen (the video half of the former shared `MediaStudio`) |
| `web/src/lib/components/media/ImageUpscale.svelte` | the manual Upscale action |

Tests: `backend/tests/test_image_pipeline.py`, `web/src/lib/media/image.test.ts`, `web/e2e_media/image-pipeline.spec.ts`.
