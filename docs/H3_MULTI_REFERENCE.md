# MiniMax H3 reference pictures (0.13.2)

MiniMax H3 reference-to-video ("Ref2VA") takes up to **nine reference pictures**; the same node also accepts up to three reference videos and three reference
audio clips (twelve inputs in all). This release wires the **pictures** end to end. Videos and audio are not wired (see the end).

## What the person sees

- **Video in the one composer.** With a model that takes references (MiniMax H3), pictures added to the message are *references*, named **Image 1 ... Image N** in the
  order shown. Pick or drop many at once, add one at a time (the Add card), drag or Alt+arrow to reorder, remove, replace. The numbers follow the places.
- **One picture** is a **first frame** (image-to-video, as before) unless it is marked **Reference**. **Two or more** are always references. A first frame and
  references exclude each other (they are different MiniMax checkpoints), so the page shows one mode at a time and never mixes them.
- **The tenth picture** is refused when it is added ("... takes at most 9 reference pictures"), never attached and ignored.
- **Naming them in the prompt.** Small chips (Image 1 ... Image N) write `<Picture N>` at the caret. Typing `Image 3` or `Picture 3` also works on the plain H3 model
  (the engine normalises it). A picture the prompt never names may be ignored by the model; the engine reports it as a warning.
- **The result** shows the pictures it was made from, labelled Image N.
- **OpenJutsu Studio, "Make a video from up to nine pictures".** A project with no source video (the engine's `openjutsu-reference-video` profile needs none): References,
  Operation (the description, with the same chips), Model and output (quality, aspect ratio, Enhance to 2K, length), Generate.
- **The message box with the OpenJutsu Reference model** uses the engine's reference policy (nine), not the 64 files it accepts.

## The `'target' is too long.` bug

`studio_svc.build_inputs` copied the Studio's single "Describe the subject" text into every engine input listed for the operation: for a swap that is `target` (what the
tracker searches for; the engine limits it to **120** characters) *and* `prompt` (500). The engine's limit then surfaced through `media_svc.validate_profile_inputs` as the bare
input name, for any description of 121 to 500 characters. Fixed by publishing the limit (`subject_limit` per mode and model in `/api/studio/capabilities`, from the engine's
own `inputs_schema`), showing it with a live count, refusing with a sentence in every entry point, and no longer shortening anything (the advanced-swap `roles` text used to be
cut at its limit). Messages, in the schema's own words: *"What to replace is 121 characters; this takes up to 120. Shorten it by 1."*

## API

| Entry point | What changed |
|---|---|
| `POST /api/chat/conversations/{id}/generate` (`operation: "video"`) | new `references: [ids]` (ordered). Two or more attached pictures are references by default. `source_id` + `references` is refused. More than the model takes: `422 too_many_pictures`; a model with no reference mode: `422 unsupported`. The message `meta` has `refs` and `ref_mode`. Regenerate repeats the same ordered references. |
| `POST /api/media/jobs` | new `references: [ma_/at_ ids]` for a video model with a reference mode. The job's `params.references` is `[{image: 1, asset: "ma_..."}]`. |
| `GET /api/media/options?kind=video` | each model has `ref_cap` (0 = no reference mode), `references`, `mode_pictures`. |
| `POST /api/media/profile-jobs` | more pictures than the engine's `reference_policy` for the operation is refused (it used to be passed on and silently unused). Text over an input's `max_length` is refused with the plain sentence above. |
| `POST /api/studio/projects` | `source_asset` is optional (a mode whose `needs.video` is false). |
| Work Mode `generate_video` | `inputs.reference_images: [paths]` (1..cap, cap shown as `references` in `list_models`); not together with `start_image`. |

## The engine contract this release relies on

For the plain video model `minimax-h3` (`GET /v1/capabilities`):

- `modes` contains `r2v`; `references: 9`; `mode_pictures: {"t2v": 0, "i2v": 1, "r2v": 9}`. Semechka's limit for a model is `mode_pictures.r2v`, else `references` when `r2v` is a mode.
- `POST /v1/jobs {kind: "video", simple: {model: "minimax-h3", prompt, extra_references: [<1..9 upload ids>], width, height, frames, fps, seed}}` runs Ref2VA with **all** the pictures
  conditioning the model, in the order given (`<Picture 1>` ... `<Picture N>`). `start_image` together with `extra_references` is a 422. `t2v` (no pictures) and `i2v` (`start_image`) are unchanged.
- The engine normalises `Image N` / `Picture N` in the prompt to `<Picture N>`, and reports in `applied` the pictures used and a warning for a picture the prompt never names.

For the profile `openjutsu-reference-video`: `reference_policy.reference_video = {min: 1, active_max: 9}`, `inputs_schema.refs`, `prompt` (max 2000), `aspect`, `resolution`, `seconds`.
For `openjutsu-minimax-h3`: `target` max_length 120, `prompt` 500, `roles` 800, `object_target` 200 (the Studio reads these; none is hard-coded in the page).

## Limits and what is not supported

- Nine pictures is the model's limit; a model may publish fewer and then that number is used everywhere.
- **Reference videos (up to 3) and reference audio (up to 3) are not wired.** The ComfyUI node `MiniMaxH3ReferenceToVideo` has `ref_videos`, `ref_video_audios` and `ref_audios` inputs,
  but the engine does not offer them and the Library has no audio items yet. Nothing in the pages pretends otherwise.
- Pictures are sent as they are (the engine downsizes above 2048 px). No collage, no repeated single-picture calls.

## Tests

`backend/tests/test_h3_references.py` (media API, conversation, regenerate, 1/2/4/9, 10, mixing, ordering, removed picture), `test_studio_limits.py` (limits, boundaries, no-video project,
nine pictures to the engine in order), `test_work_engine.py` (Work `reference_images`), `web/src/lib/media/roles.test.ts`, and the browser spec `web/e2e_media/h3-refs.spec.ts`
(the assertion in each is the engine's record of the sha256 of every picture, in order).
