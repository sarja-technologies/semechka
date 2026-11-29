# semechka-workhost API (v1) - authoritative contract

The execution host for Semechka Work (PLAN.md section 5.2). One FastAPI process (`semechka_workhost`), systemd user unit
`semechka-workhost.service` of the locked account `workrun` on Aurora, port **8871**, HTTPS only.
Caller: Semechka (`backend/semechka/work/execution.py`, `WorkhostClient`). Nothing else may call it.

The service accepts **no** image names, mounts, flags, capabilities, devices or networks from the caller: only the named
templates below, with every requested limit clamped to the service's ceilings.

## 1. Transport and authentication

- TLS with the workhost's own CA (`ca.pem`, pinned by the client). Server certificate SANs: `192.168.20.98`,
  `192.168.20.115`, `aurora`, `jazni`. TLS 1.2+.
- Source address allowlist in the service (config `allowed_clients`), plus ufw on Aurora: TCP 8871 from `192.168.20.193` only.
- Every request except `GET /health` and `GET /v1/health` carries four headers:

| Header | Value |
|---|---|
| `X-WH-Key` | key id = `"k-" + hex(sha256(key))[:12]` (lets the service hold several keys, e.g. during rotation) |
| `X-WH-Ts` | Unix time in whole seconds (decimal) |
| `X-WH-Nonce` | 16-64 characters `[A-Za-z0-9_-]`, unique per request |
| `X-WH-Sig` | `hex(HMAC-SHA256(key, canonical))` |

```
canonical = METHOD "\n" PATH "\n" QUERY "\n" TS "\n" NONCE "\n" hex(sha256(BODY))
```
- `METHOD` upper case. `PATH` = the request path exactly as sent on the wire (percent-encoded, no query), e.g.
  `/v1/workspaces/wpj_1/file`. `QUERY` = the raw query string exactly as sent, without `?` (empty string if none).
  `BODY` = the raw request body bytes (empty body: `sha256(b"")`).
- The key file holds the key as hex (64 hex characters = 32 random bytes); the HMAC key is the decoded bytes.
- Rejected with `401` (`{"detail":{"code","message"}}`): unknown key id (`unknown_key`), `|now - TS| > 120 s` or a TS older
  than the service's start (`stale_request`), a nonce seen in the last 240 s (`replayed_request`), a wrong signature
  (`bad_signature`), missing headers (`unauthorized`). Comparison is constant time. A source address outside the allowlist
  gets `403 forbidden_client` before the body is read.
- Request bodies are limited to 65 MiB (`413 too_large`).

## 2. Conventions

- JSON in and out (`application/json`) unless stated. Errors: HTTP status + `{"detail": {"code": str, "message": str}}`;
  messages are safe to show to a person and never contain file contents, keys or host paths.
- Ids: workspace `^[A-Za-z0-9_-]{1,64}$`, instance `^[A-Za-z0-9_-]{1,32}$`, session `s-<24 hex>`, exec `x-<24 hex>`.
- Workspace paths: relative, `/`-separated, no `..`, no NUL, at most 1024 bytes (255 per component). A leading `/work/`
  (the mount point inside the container) is accepted and stripped; any other absolute path is refused. Symlinks are
  never followed by the service (every component is opened with `O_NOFOLLOW`); writing through or onto a symlink is refused.
- Times are Unix seconds (float).

Common error codes: `bad_request` 400, `unauthorized` 401, `forbidden_client` 403, `not_found` 404, `conflict` 409,
`idempotency_conflict` 409, `too_large` 413, `capacity` 503 (with `Retry-After`), `template_unavailable` 503,
`egress_unavailable` 503 (the host egress policy is not active, so nothing networked is started), `research_unavailable` 503,
`disk_low` 507 (free space on the data disk below the floor, default 50 GB), `quota_exceeded` 507, `timeout` 504,
`runtime_error` 502 (podman failed; message is generic), `internal` 500.

## 3. Templates and ceilings (service config; defaults shown)

| Template | Image | Main process | Network | Memory MB (default / min / max) | CPUs (default / max) | pids |
|---|---|---|---|---|---|---|
| `work` | `localhost/semechka-work:1` | `sleep infinity` | `none` (default) or `egress` | 2048 / 256 / 4096 | 2 / 2 | 512 |
| `browser` | `localhost/semechka-browser:1` | in-container browser daemon (one persistent page) | always `egress` | 3072 / 1024 / 3072 | 2 / 2 | 1024 |

Every session container: rootless podman (crun) as `workrun`, `--user 1000:1000` in the account's default rootless user
namespace (no `--userns`), so container uid 1000 is a subordinate host uid (166535 on Aurora) and never `workrun` itself,
which holds the keys. Workspace files are therefore owned by that subordinate uid; the service manages them through a
small helper that runs inside the same user namespace (`podman unshare`, `semechka_workhost/fsd.py`). Further flags:
`--cap-drop ALL`, `--security-opt no-new-privileges`, `--read-only`, tmpfs `/tmp` and `/home/work`, `--init`,
`--pids-limit`, `--memory X --memory-swap X`, `--cpus`, `--ulimit core=0`, `--http-proxy=false`, `--pull never`, labels
`semechka.work=1 semechka.instance semechka.workspace semechka.session semechka.deadline semechka.template`, and exactly one
bind mount: the workspace directory at `/work`. `network=none` -> `--network none`; `egress` -> `--network pasta:--no-map-gw`
behind the host nft table `inet semechka_work` (no RFC1918, CGNAT, link-local, loopback except the DNS stub, ULA, IPv6
link-local/loopback). Host ceilings: at most 6 running sessions, 9216 MB of summed session + research memory limits,
TTL 60 s - 24 h (default 1 h), sessions idle (no exec, no API use) for 30 min are closed.

## 4. Endpoints (all under `/v1` except `/health`)

### Health and capacity
```
GET /health, GET /v1/health          unsigned -> {"ok": true}
GET /v1/capacity -> {
  "accepting": bool,                 # false when disk is low, the egress policy is down for egress work, or at capacity
  "mem_limit_mb": int,               # budget for summed container memory limits
  "mem_reserved_mb": int,            # summed limits of running sessions + research containers
  "mem_used_mb": int | null,         # measured memory.current of the workrun slice (null if unreadable)
  "running": int, "max_running": int,
  "execs_running": int, "max_execs": int,
  "templates": ["work", "browser"],  # templates whose image is present
  "egress": bool,                    # host egress policy verified active (self-test)
  "search": bool, "fetch": bool, "browser": bool,
  "disk_free_gb": float, "disk_min_free_gb": float,
  "problems": [str]                  # human-readable reasons something is unavailable
}
```

### Workspaces
```
PUT    /v1/workspaces/{ws}   {"instance": str, "quota_mb": int (64..51200, default 5120)}
         -> {"id", "instance", "quota_mb", "used_mb", "created": bool}      # idempotent; 409 if ws belongs to another instance
GET    /v1/workspaces/{ws}   -> {"id", "instance", "quota_mb", "used_mb", "sessions_open": int}
DELETE /v1/workspaces/{ws}?force=0|1  -> {"id", "deleted": true}            # 409 while sessions are open unless force=1
GET    /v1/workspaces/{ws}/tree?path=&depth=1..6&limit=1..5000 (default 2000)
         -> {"path", "entries": [{"path", "kind": "file"|"dir", "size", "mtime"}], "truncated": bool}  # symlinks omitted
GET    /v1/workspaces/{ws}/file?path=&max_bytes=1..67108864 (default 2000000)
         -> raw bytes, application/octet-stream; headers X-WH-Size (full size), X-WH-Truncated (0|1)
PUT    /v1/workspaces/{ws}/file?path=   raw body (<= 64 MiB) -> {"path", "size", "sha256"}   # atomic replace, parents created
DELETE /v1/workspaces/{ws}/file?path=   -> {"path", "deleted": true, "kind": "file"|"dir"} # a dir is removed recursively
POST   /v1/workspaces/{ws}/move  {"from": path, "to": path, "overwrite": false} -> {"from", "to"}
```
Writes are refused with `quota_exceeded` when the workspace would exceed its quota and with `disk_low` below the disk floor.
The quota is measured (allocated blocks, re-measured at most every 30 s), not a filesystem quota: the reaper cancels running
execs of a workspace above 125 % of its quota.

### Sessions
```
POST   /v1/sessions {"workspace": ws, "template": "work"|"browser", "network": "none"|"egress",
                     "mem_mb": int, "cpus": float, "ttl_s": int, "labels": {k: v}}
         -> 201 {"id", "state": "running", "workspace", "instance", "template", "network", "mem_mb", "cpus", "pids",
                 "ttl_s", "deadline", "created_at", "last_used_at", "labels", "execs_running", "ended_at", "end_reason"}
GET    /v1/sessions/{id}            -> session (states: running | exited | closed | expired | idle_closed | lost)
GET    /v1/sessions?label=k=v&workspace=&state=   -> {"sessions": [session]}   # label may repeat (AND)
DELETE /v1/sessions/{id}            -> session (state closed); idempotent
```
Returned limits are the clamped values actually applied. Labels: up to 8, key `^[a-z0-9_.-]{1,40}$`, value
`^[A-Za-z0-9_.:@-]{0,80}$` (stored as container labels `semechka.l.<k>`; informational only).

### Exec
```
POST /v1/sessions/{id}/exec {"argv": [str] | "shell": str, "cwd": "/work", "env": {str: str}, "timeout_s": 600,
                             "idempotency_key": str?}
       -> {"exec_id", "existing": bool, "state"}
GET  /v1/exec/{id}?tail=16384      -> {"exec_id", "session", "state": "running"|"done"|"lost", "exit_code": int|null,
                                       "signal": int|null, "timed_out", "cancelled", "oom_killed", "stdout_tail",
                                       "stderr_tail", "truncated", "output_bytes", "started", "ended"}
GET  /v1/exec/{id}/stream?offset=0  text/event-stream (Last-Event-ID is accepted as the offset)
POST /v1/exec/{id}/cancel          -> {"exec_id", "state"}   # idempotent
```
- Exactly one of `argv` (1-256 strings) or `shell` (run as `/bin/bash -c`, <= 100 000 chars). `cwd` must be under `/work`,
  `/tmp` or `/home/work`. `env`: <= 64 entries, names `^[A-Za-z_][A-Za-z0-9_]{0,63}$`, values <= 8192 chars. They reach
  the process through the exec's stdin channel, never through the host command line. `timeout_s` 1..7200.
- `idempotency_key` (`^[A-Za-z0-9_.:-]{1,128}$`): the same key on the same session returns the same exec
  (`existing: true`), whether it is running or finished; the same key with a different command is `409 idempotency_conflict`.
- The exec runs detached from the API process (supervisor in its own transient user unit `swx-<exec_id>`), so it survives
  a workhost restart and is re-discovered; an exec whose supervisor vanished without an exit record becomes `lost`.
- `exit_code`: the process's code; `125` = the container was unavailable; `signal` set when the process died of a signal
  (exit 128+n). `oom_killed`: the container's memory limit killed it.
- Output (stdout and stderr) is persisted on the host, invisible to the container, capped at 16 MiB per exec
  (`truncated: true` beyond). Tails are bounded (`tail` 1..262144 bytes per stream).
- Stream events: `event: output`, `id: <next offset>`, `data: {"offset", "next", "stream": "stdout"|"stderr", "text"}`;
  then one `event: end` with the same body as `GET /v1/exec/{id}` (tails omitted); `: ka` comments every 15 s. Offsets
  are byte offsets into the persisted record log; only offsets the service sent (or 0) are valid (`400 bad_offset`).
  A stream ends after 30 min at most; reconnect with the last id.
- Cancel / timeout: the process group gets SIGTERM, then SIGKILL after 10 s. A process that outlives its supervisor is
  bounded inside the container as well (its own deadline = timeout + 5 s).
- At most 4 running execs per session and 16 in total (`503 capacity`).

### Browser (template `browser`)
```
POST /v1/sessions/{id}/browser {"action": "goto"|"click"|"type"|"press"|"scroll"|"back"|"screenshot"|"extract"|"wait", ...}
       -> {"url", "title", "text"?, "links"?, "screenshot_b64"?, "screenshot_format"?, "status"?, "field_type"?}
```
| action | parameters |
|---|---|
| `goto` | `url` (http/https only), `wait_until` `load`\|`domcontentloaded`\|`networkidle` (default `load`), `timeout_ms` <= 45000 |
| `click` | `selector` or `text` or `x`,`y` |
| `type` | `text`, optional `selector` (fills it; reports its `field_type`, e.g. `password`), optional `submit` (presses Enter) |
| `press` | `key` (Playwright key name), optional `selector` |
| `scroll` | `dx`, `dy` (pixels, default 0 / 600) |
| `back` | - |
| `screenshot` | `full_page` (default false). 1280x800 viewport, PNG <= 1.5 MB; a larger capture is re-encoded as JPEG (`screenshot_format: "jpeg"`) |
| `extract` | `max_chars` (default 20000, <= 200000), optional `selector`; returns `text` and `links` [{`text`,`href`}] (<= 200) |
| `wait` | `ms` (<= 15000) or `selector` |

One persistent page per session; downloads are refused; only http/https top-level navigation. Page content is untrusted
data. Errors: `400 browser_error` (bad selector, navigation failure) or `504 timeout`.

### Research
```
POST /v1/search {"q": str (1..500), "categories": str?, "time_range": "day"|"week"|"month"|"year"?, "language": str?, "page": 1..10}
       -> {"query", "page", "results": [{"url", "title", "snippet", "engine", "engines": [str], "published": str|null}],
           "engines_failed": [{"engine", "reason"}]}
POST /v1/fetch {"url": str, "max_bytes": int (<= 20000000, default 5000000), "render": bool}
       -> {"url", "final_url", "status", "content_type", "title", "text", "byline", "published", "links": [str],
           "bytes": int, "bytes_sha256", "text_sha256", "retrieved_at" (ISO 8601 UTC), "truncated": bool,
           "redirects": [str], "rendered": bool, "pdf": {"pages": int, "page_texts": [str]} | null}
```
- Search goes to a pinned SearXNG (JSON format) inside the research pod; fetch and every HTML/PDF parse run in the research
  container of the same pod (`localhost/semechka-research:1`), never in the workhost process. The pod is started on first
  use and stopped after 30 min idle. The workhost talks to it over a unix socket in a private bind-mounted directory; the
  pod has no published ports.
- Fetch: http/https only, no credentials in the URL, at most 5 redirects, every hop re-checked (public addresses only; the
  host nft table enforces the same), body capped at `max_bytes`, main-text extraction (trafilatura), PDF text per page
  (poppler `pdftotext`), sha256 of the raw bytes and of the extracted text. `render: true` loads the page in headless
  Chromium inside the research container first. An HTTP error page of the site (4xx/5xx) is not a failure: it is
  returned with its `status`. Failures come back as `{"detail": {"code", "message"}}` with HTTP 502 (or 504 for
  `timeout`, 400 for `bad_request`) and one of the codes `blocked_address` (not a public address, checked for every
  redirect hop), `connect_failed`, `too_many_redirects`, `unsupported_type`, `too_large` (a PDF above `max_bytes`),
  `http_error` (a malformed response or broken compression), `timeout`, `fetch_failed`; search: `search_failed`.

## 5. Operational guarantees
- SIGTERM: the API process exits within a few seconds (streams are closed); execs and containers keep running and are
  re-discovered on start. Unit: `Restart=on-failure` with a start limit, never `Restart=always`.
- Start-up reconcile and a reaper every 30 s: expired (deadline) and idle sessions closed, containers labelled
  `semechka.work=1` without a live session removed, exited containers marked, lost execs marked, egress policy re-tested
  (if it is not active, every networked container is stopped and egress requests are refused).
- Structured JSON logs on stderr (journal): method, path, status, duration, key id, ids. Never secrets, bodies or file contents.
