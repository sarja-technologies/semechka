# Video Editor (0.14.0)

A timeline editor for ordinary video files. It is independent of OpenJutsu Studio: it works on any video in the person's Library (uploads, edited copies, results of any generator).

**Project.** `editor_projects` (id, owner, title, encrypted JSON document, version). The document names Library files by id and stores per clip the part used (`start`, `end` in source
seconds), `volume` (0 to 2), `mute`, `rotate`, `flip` and a `crop` in the rotated picture, plus the project `canvas` (aspect, fit, fps) and master `volume`. A save carries the version
last read; a stale one is refused (409) and the page offers "load the other version" or "keep mine".

**API** (`/api/editor`, owner-only; someone else's project or file is the same 404/422 as a missing one): `GET/POST /projects`, `GET/PUT/DELETE /projects/{id}`,
`POST /projects/{id}/export` (returns a task; follow and cancel with `/api/media/edits/{id}` like any edit).

**Export.** Sources are decrypted into private scratch files, one ffmpeg run composes every clip (rotate, mirror, crop, fit on the canvas, fps, trim) and concatenates picture and sound
(silence for clips without sound or muted), applies the volumes, encodes MP4 (libx264 + AAC) or WebM (libvpx-vp9 + Opus), and the file is stored as a Library video (origin `export`). Limits:
60 clips, 60 minutes, 4096 px on a side, the server's upload cap on the result, one export per person at a time, four on the server.

**Preview** is drawn in the browser from the same description (canvas), so what is seen is what is exported; volumes above 100% are exported but cannot be previewed louder than the browser allows.
