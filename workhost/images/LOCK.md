# Image lock

Base images are pinned by digest in `LOCK.env` (used by `build.sh`, which `setup/80-images.sh` runs as `workrun`).
SearXNG reports version `2026.11.29-254cb8159` for the pinned digest. Python packages inside the images are pinned in the
Containerfiles; each image keeps the full `pip freeze` at `/opt/semechka/pip-freeze.txt`.

| Image (built locally) | From | Contents |
|---|---|---|
| `localhost/semechka-work:1` | python 3.12 slim (bookworm) + node 22 | git, build-essential, ripgrep, jq, poppler-utils, fonts, numpy/pandas/matplotlib/scipy, xrun.py |
| `localhost/semechka-browser:1` | semechka-work:1 | Playwright 1.65.2 + Chromium headless shell, browserd.py, bctl.py |
| `localhost/semechka-research:1` | semechka-browser:1 | trafilatura 2.4.0, httpx 0.28.1, researchd.py |
| `localhost/semechka-searxng:1` | searxng/searxng (pinned digest) | settings.yml with JSON output, limiter off, a per-build secret key |

To update: change a digest in `LOCK.env`, run `setup/80-images.sh`, then `setup/ops.sh restart` (the service re-reads the
installed images at start and every ~5 minutes).
