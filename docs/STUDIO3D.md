# 3D Studio

Experiments > 3D Studio (`/studio3d`). Native screens in Semechka; the work runs on the Spark through two private services, and the browser only ever talks to Semechka.

| What | Service | Notes |
|---|---|---|
| Image to 3D (TRELLIS.2, Hunyuan3D 2.1), multi-view (Hunyuan3D-2mv), reference analysis (Qwen3-VL-32B), mesh tools (Blender) | Studio3D, `http://127.0.0.1:8852` on the Spark | Bearer token on every `/api` call |
| Photos to 3D (COLMAP + OpenMVS) | photogrammetry service, `http://127.0.0.1:8850` | private networks only, no token |

## Configuration (environment, never the database)

| Variable | Meaning |
|---|---|
| `SEMECHKA_STUDIO3D_URL` | Studio3D base URL. Empty: 3D Studio is off and says so (`operations.studio3d` in `/api/me`). |
| `SEMECHKA_STUDIO3D_TOKEN_FILE` | File holding the Studio3D bearer token (default `<data dir>/studio3d-token`). Read on every call; never stored, logged or returned. |
| `SEMECHKA_RECON3D_URL` | Photogrammetry service base URL. Empty: the Photos tab is hidden. |

Staging: `~/.config/systemd/user/semechka-staging.service.d/studio3d.conf` sets the three variables; the token file is `~/semechka-deploy/secrets/studio3d.token`, a symlink to the service's own token file so a rotation follows.

## Who may use it, and whose jobs they see

* Anyone who can use Images or Videos (same switch as the other Experiments).
* Ownership lives in Semechka (`studio3d_jobs`, `studio3d_uploads`, `studio3d_projects`, created by `create_all`; dropped by `migrate --to`): someone else's id is a 404. An administrator with `admin.users.manage` can list everyone's jobs (`scope=all`), open them and cancel them.
* Limits per person: 24 jobs an hour, 4 queued or running at once, 80 upload requests an hour, 40 MB per picture or mesh (60 MB per photo), 16 references, 200 photos per project.

## Honest state

* A job's status, stage, progress and wait reason are exactly what the service last reported. GPU jobs wait while the Spark lacks memory or swap is above its limit ("Waiting for memory", with the service's own reason); that is shown as waiting, never as an error.
* When a service cannot be reached, the screens say so and show the last stored state of each job.
* Mesh statistics come from the service's validation of the file. A GPU generation only succeeds if a valid mesh exists.
* Server paths are removed from every message, log line and file list before it reaches a browser.
* AI models produce an estimate of shape and unseen sides; photo reconstruction measures from photos and states whether its scale was checked ("Measured", "Scaled from a distance you gave", "Unscaled").

## API (`/api/studio3d`)

`GET status` - `POST uploads?kind=image|mesh` - `POST jobs`, `GET jobs?scope&limit&before`, `GET jobs/{id}`, `POST jobs/{id}/cancel`, `DELETE jobs/{id}` (remove from history), `GET jobs/{id}/log`, `GET jobs/{id}/files/{path}[?download=1]` (streams; only files the job listed, mesh/texture types only) - `GET recon/presets`, `GET|POST recon/projects`, `GET recon/projects/{id}`, `POST recon/projects/{id}/images`, `GET recon/projects/{id}/images/{iid}/thumb`, `PATCH .../images/{iid}`, `POST recon/projects/{id}/jobs`.

## Tests

* `backend/tests/test_studio3d.py`: the routes against doubles that speak the services' real HTTP contracts (`fake_studio3d.py`).
* `backend/tests/test_studio3d_real.py`: the REAL Studio3D (CPU Blender jobs only), skipped unless `STUDIO3D_REAL_URL` and `STUDIO3D_REAL_TOKEN_FILE` are set.
* `web/e2e_3d/stub.spec.ts` and `real.spec.ts` (`web/playwright.studio3d.config.ts`): real Chrome. The viewer is three.js bundled with the app (no CDN); it draws a real GLB, orbits, and switches textured / geometry / wireframe.

## Rollback

Reinstall the previous wheel and restart the unit; `migrate --to` drops the three tables (`UNVERSIONED_TABLES`). The services keep their own files either way.
