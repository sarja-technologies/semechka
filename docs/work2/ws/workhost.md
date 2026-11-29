# Workstream "workhost": the Aurora execution host and its Semechka client

Branch `work2/workhost`. Contract: [`workhost/API.md`](../../../workhost/API.md) (PLAN.md 5.2). Deployed and running on
Aurora since 2026-11-30 as the user unit `semechka-workhost.service` of the locked account `workrun`, port 8871 (TLS).

## What was built

1. **`semechka-workhost`** (`workhost/semechka_workhost/`), a FastAPI service.
   - **Auth.** TLS with its own CA. Every `/v1` request is HMAC-signed: `X-WH-Key`, `X-WH-Ts` (±120 s), `X-WH-Nonce`
     (replay cache) and `X-WH-Sig`, compared in constant time. The source-IP allowlist and the body limit are checked
     before routing. `/health` is unsigned and answers only `{"ok": true}`.
   - **Templates.** Only `work` and `browser`, with limits clamped to their ceilings.
   - **Podman command lines.** Built in one place (`podman.py`), then re-parsed against an allowlist before every run.
     - Required: `--cap-drop ALL`, `no-new-privileges`, `--read-only`, tmpfs `/tmp` + `/home/work`, `--user 1000:1000`,
       pids/memory (memory-swap = memory)/cpus limits, `--init` and `--pull never`.
     - Labels: `semechka.work=1` and `semechka.instance`, `semechka.workspace`, `semechka.session`, `semechka.deadline`.
     - Exactly one bind mount: the workspace directory at `/work`.
     - Never present: sockets, `--userns`, `--privileged`, devices, or host namespaces.
   - **Workspaces.** Stored under `/mnt/storage/semechka-work/ws/<instance>/<id>/`.
     - Ids match `[A-Za-z0-9_-]`. Every path is walked by file descriptor with `O_NOFOLLOW`, so traversal, symlinks,
       FIFOs and devices are refused.
     - Writes are atomic. Each workspace has a quota (507 `quota_exceeded`).
   - **Execs.**
     - Each exec has its own supervisor in a transient user unit `swx-<id>`, so execs survive an API restart. Output is
       kept on the host as a framed log with byte offsets, streamed as SSE (resumable with `offset` or
       `Last-Event-ID`), and also kept as a bounded tail.
     - The idempotency key re-attaches to the same exec (409 for a different command under the same key). Timeouts are
       enforced.
     - Cancel sends TERM to the process group, then KILL after 10 s. OOM is detected through the container cgroup's
       `memory.events`.
   - **Browser.** Playwright Chromium daemon in the `browser` container, 1280x800. Actions:
     goto/click/type/press/scroll/back/screenshot/extract/wait. PNG screenshots of at most 1.5 MB (JPEG fallback).
   - **Research pod `swk-research`.**
     - Runs pinned SearXNG (JSON format) plus a research daemon, sharing one pasta egress namespace, with no published
       ports.
     - The API reaches the daemon over a unix socket in a private directory.
     - Fetch: size cap, every redirect hop re-checked against public addresses, trafilatura extraction, PDF text per
       page, sha256 of the bytes and of the text, and an optional rendered (Chromium) fetch.
     - Started on demand and stopped after 30 min idle.
   - **Reaper** (at start and every 30 s). It handles:
     - deadline/TTL, idle close (30 min), lost and exited containers, orphan removal, lost execs and quota runaways;
     - an egress-policy self-test, which closes networked sessions if the policy is gone;
     - a disk watchdog: below 50 GB free, new work is refused with 507 `disk_low`;
     - a capacity endpoint and host ceilings: 6 sessions, 9216 MB summed limits, 16 execs.
   - **Logs.** Structured JSON logs without secrets, bodies or file contents. SIGTERM: exits in about 1 s.
     `Restart=on-failure` with a start limit.
2. **Container user is not `workrun`.** Containers run as uid 1000 in the account's default rootless namespace, which is
   host subuid **166535**. The account holding the keys (uid 1001) therefore never owns container processes.
   - Workspace files are managed by `fsd.py`, a small helper that runs inside the same user namespace
     (`podman unshare`) and uses the same fd-walking code.
   - Why: the first design (`--userns keep-id`) made podman chown-copy the whole 1 GB image for every session. This was
     measured at more than 5 minutes and was abandoned. It also mapped the container user onto `workrun`. A session now
     starts in about 0.8 s.
3. **Setup scripts** (`workhost/setup/`). Idempotent and commented, run as root on Aurora through the stdin sudo helper:
   - `10-packages` installs podman, crun, uidmap, passt, slirp4netns, catatonit and dbus-user-session.
   - `20-account` creates `workrun`, uid 1001.
     - The account is locked: shell `nologin`, no extra groups, subuids 165536+65536, linger enabled.
     - Data root `/mnt/storage/semechka-work`, mode 0750.
     - Slice drop-in `user-1001.slice`: MemoryMax=10G, MemoryHigh=8G, MemorySwapMax=0, CPUQuota=400%, TasksMax=3000.
   - `30-egress-nft` adds a separate nft table `inet semechka_work`, loaded by `semechka-work-egress.service`.
     - Matched by socket owner uid 1001.
     - Blocked destinations: 0/8, 10/8, 100.64/10, 127/8, 169.254/16, 172.16/12, 192.168/16, the test, benchmark and
       multicast ranges, and IPv6 `::/127`, `::ffff:0:0/96`, `fc00::/7`, `fe80::/10` and `ff00::/8`.
     - The only exception is the DNS stub 127.0.0.53:53. Blocked TCP gets a reset; everything else is dropped.
   - `40-ufw` adds one rule: 8871/tcp from 192.168.20.193 only.
   - `50-podman-config` puts storage on `/mnt/storage` with native rootless overlay (nothing lands on `/`).
   - `60-secrets` generates the CA, the server certificate (SANs 192.168.20.98, 192.168.20.115, aurora, jazni) and
     `hmac.key`, all 0600 and owned by `workrun`.
   - `70-deploy` creates the venv and the unit. `80-images` runs a detached build.
   - Helpers: `ops.sh` (status, logs, restart, build-status, images), `probe-key.sh`, `export-client-secrets.sh` and
     `99-uninstall.sh`.
4. **Images** (`workhost/images/`, bases pinned by digest in `LOCK.env`):
   - `semechka-work:1`: Python 3.12, Node 22, git, build-essential, ripgrep, jq, poppler-utils, numpy, pandas,
     matplotlib, scipy and fonts.
   - `semechka-browser:1`: the work image plus Playwright 1.65.2 Chromium.
   - `semechka-research:1`: trafilatura plus the research daemon.
   - `semechka-searxng:1`: SearXNG 2026.11.29 with baked settings, running as uid 977.
5. **Semechka client** `backend/semechka/work/execution.py` (section D) plus the setting `work2.exec_backend` (in a
   marked block of `settings_reg.py`).

## File map
```
workhost/API.md                      contract (auth, errors, templates, endpoints, guarantees)
workhost/requirements.txt            fastapi 0.163.1, uvicorn 0.54.0, httpx 0.28.1
workhost/semechka_workhost/
  __main__.py   serve | xsup | keyid | egress-check        app.py      routes, Service (startup/reaper/shutdown)
  auth.py       sign/verify, nonce cache, ASGI middleware   config.py   Config/Template, load(), ensure_dirs()
  podman.py     argv builders + allowlist assertion, run()  sessions.py workspaces, sessions, capacity, reaper
  execs.py      exec start/status/stream/cancel/reconcile   xsup.py     per-exec supervisor (own unit, stdlib only)
  paths.py      fd-walking workspace file operations        fsd.py      file helper inside the user namespace
  fsclient.py   API side of fsd (FsHelper, RemoteWorkspace) research.py research pod lifecycle + UDS client
  store.py      SQLite state (WAL)                          netcheck.py egress-policy self-test (UDP EPERM)
workhost/images/{work,browser,research,searxng}/            Containerfiles, xrun.py, browserd.py, bctl.py, researchd.py
workhost/images/build.sh LOCK.env LOCK.md                   pinned build
workhost/setup/*.sh                                         root setup/ops scripts (above)
workhost/tests/                                             unit tests + fake_podman.py (test double) + live_probe.py
backend/semechka/work/execution.py                          client (D)
backend/tests/test_work2_execution.py                       client tests (fake host over real TLS)
```

## Exported interfaces (`semechka.work.execution`)
```python
class ExecRefused(ExecUnavailable):            # .code (host error code), .status (HTTP status)
def sign(key: bytes, method: str, path: str, query: str, ts: str, nonce: str, body: bytes) -> str
class WorkhostClient:                          # ExecBackend + ResearchClient; name = "aurora"
    def __init__(self, base_url: str, ca_file: str, key_file: str, instance: str, *, timeout: float = 30.0)
    key_id: str; capabilities: set[str]        # narrowed by capacity() to what the host offers now
    async def capacity(self) -> dict
    async def ensure_workspace(self, workspace_id: str, *, quota_mb: int = 5120) -> None
    async def delete_workspace(self, workspace_id: str, *, force: bool = False) -> None
    async def open_session(self, workspace_id: str, *, template="work", network="none", mem_mb=2048, cpus=2.0,
                           ttl_s=3600, labels: dict | None = None) -> str
    async def session(self, session_id: str) -> dict
    async def list_sessions(self, *, label=None, workspace=None, state=None) -> list[dict]
    async def close_session(self, session_id: str) -> None          # already-gone = done
    async def exec(self, session_id: str, *, shell=None, argv=None, cwd="/work", env=None, timeout_s=600,
                   idempotency_key=None) -> str
    async def exec_status(self, exec_id: str) -> ExecResult
    async def exec_detail(self, exec_id: str) -> dict                # signal, timed_out, cancelled, oom_killed, ...
    async def exec_events(self, exec_id: str, offset: int = 0, *, max_reconnects: int = 5) -> AsyncIterator[dict]
    def exec_stream(self, exec_id: str, offset: int = 0) -> AsyncIterator[str]   # async generator
    async def exec_cancel(self, exec_id: str) -> None
    async def list_files(self, workspace_id: str, path: str = "", depth: int = 1) -> list[FileEntry]
    async def read_file(self, workspace_id: str, path: str, max_bytes: int = 2_000_000) -> bytes
    async def write_file(self, workspace_id: str, path: str, data: bytes) -> None
    async def delete_file(self, workspace_id: str, path: str) -> None
    async def move_file(self, workspace_id: str, src: str, dst: str, *, overwrite: bool = False) -> None
    async def browser(self, session_id: str, action: dict) -> dict
    async def search(self, q: str, *, categories=None, time_range=None, language=None, page: int = 1) -> dict
    async def fetch(self, url: str, *, max_bytes: int = 5_000_000, render: bool = False) -> dict
    async def health(self) -> bool
class SparkSandboxBackend:                     # ExecBackend; name = "spark"; capabilities = {"exec"}
    def __init__(self, host: str, image: str, ceiling: sandbox_svc.Limits, max_concurrent: int, reserve_mb: int)
    # same ExecBackend methods; exec accepts argv ["python3","-c",code] or one agent_svc.SHELL_ALLOW tool only;
    # files/browser/shell/env/network raise ExecRefused(code="unsupported"); exec_files(exec_id) -> dict[str, bytes]
def get_backend(st, s) -> WorkhostClient | SparkSandboxBackend     # raises ExecUnavailable
def get_research(st, s) -> WorkhostClient                           # raises ExecUnavailable
async def astatus(st, s) -> dict
def status(st, s) -> dict    # {backend, configured, reachable, capabilities, capacity, problems, url?, instance?, key_id?}
```
Settings read are `work2.exec_url`, `work2.exec_ca_file`, `work2.exec_key_file`, `work2.instance` and the new
`work2.exec_backend` (`auto|aurora|spark|off`). The `sandbox.*` settings are read for Tier B.

## How to test
Unit tests run on Aurora only; nothing runs on the workstation. Rsync first, then run:
```
rsync -a --delete --exclude .git --exclude node_modules --exclude web/build ./ aurora:/mnt/storage/semechka-work-dev/workhost/
ssh aurora 'cd /mnt/storage/semechka-work-dev/workhost/workhost && nice -n 10 ~/work/semechka-h3refs/.venv/bin/python -m pytest -q tests/'
ssh aurora 'cd /mnt/storage/semechka-work-dev/workhost/backend && PYTHONPATH=. nice -n 10 ~/work/semechka-h3refs/.venv/bin/python -m pytest -q tests/test_work2_execution.py tests/test_work_contract.py'
```
Live, on Aurora as the admin account, with the separate probe key from `setup/probe-key.sh add jazni`:
```
python3 -I workhost/tests/live_probe.py all --url https://192.168.20.98:8871 --ca ~/.config/swk-probe/ca.pem --key ~/.config/swk-probe/probe.key
python3 -I workhost/tests/live_probe.py restart-begin ...; sudo setup/ops.sh restart; python3 -I workhost/tests/live_probe.py restart-check ...
```

## Test evidence (2026-11-30, all on Aurora)
- **workhost unit tests:** `86 passed` in 51 s.
  - Covers auth vectors, skew, replay and unknown keys; the argv allowlist with 16 unsafe mutations; traversal, symlink,
    FIFO and quota handling; the fsd protocol and helper restart.
  - Execs use the real xsup and xrun: streaming, offsets, cancel TERM→KILL, timeout, idempotency, restart survival,
    lost supervisor, output cap.
  - API, reaper and disk watchdog. Only podman is a test double (`tests/fake_podman.py`).
- **Client tests:** `test_work2_execution.py` `9 passed`, together with `test_work_contract.py`: `21 passed`. The fake
  host runs on real TLS and verifies signatures independently. `sandbox_svc.run` is faked for the Spark backend.
- **Live probe, `live_probe.py all`:** `SUMMARY 53/53 passed in 137s`.
  - Hardening checks:
    - uid 1000; CapEff 0; NoNewPrivs 1; read-only root filesystem;
    - memory.max 1 GiB with swap 0; only `/work` mounted;
    - a symlink planted by the container is refused.
  - SSE streams 6 events over 3.0 s and resumes from an offset.
  - Cancel with TERM ignored: exit 137 (signal 9) after 11.1 s, and the process is gone (`kill -0` reports gone,
    `ps` count 0).
  - Idempotency ran the command once; a different command under the same key got 409. Timeout gives exit 143.
  - OOM at 256 MB: exit 137 with `oom_killed=true`.
  - Egress probes all refused: 192.168.20.193:8080 and :22, 192.168.20.98:7780 and :8871, 192.168.122.1:22,
    169.254.169.254:80, 127.0.0.1:8871, 10.0.0.1, 100.100.100.100 and 172.17.0.1. A DNS query to 192.168.20.1:53 got no
    answer.
  - Allowed traffic still works: the control query to 1.1.1.1:53 was answered, DNS resolves through the stub, and
    https://example.com returned 577 bytes. A `network=none` session has no network.
  - Browser: goto example.com returned 200. The screenshot is PNG 1280x800 at 75 KB and was looked at: it is the real
    page. Extract works, and LAN and `file://` targets are refused.
  - Search returned 27 results (duckduckgo, google cse). Fetching the page returned title, text and both sha256 values.
    The PDF (W3C dummy.pdf) gave text for its 1 page. LAN and metadata addresses got 502 `blocked_address`. The
    rendered fetch worked.
  - The reaper expired a TTL-60 session after 75 s.
- **Restart mid-exec:** a 40-tick exec was still running after `ops.sh restart` (about 1 s). It re-attached by
  idempotency key, the output was complete (40 ticks) and the exit was 0.
- **From the Spark:** `~/swk-probe` run with the Salted venv (Python 3.12.3) and the exported key, from 192.168.20.193.
  `5/5 passed`: health, signed capacity, bad signature 401, unknown key 401, and an exec printing `hello from 1000`.
  The scratch directory was deleted afterwards. From the workstation, 8871 times out (ufw).
- **Host effect:**
  - `semechka-work-egress.service` is active and enabled.
  - nft counters after the probes: 20 TCP resets and 287 drops.
  - ufw: `[22] 8871/tcp ALLOW IN 192.168.20.193`.
  - `user-1001.slice`: MemoryMax=10G, MemoryHigh=8G, MemorySwapMax=0, CPUQuota 400%, TasksMax=3000.
  - Container-written files are owned by 166535 on the host; `secrets/` is 0700 uid 1001.
- **Spark secrets:** `~/semechka-deploy/secrets/workhost/{ca.pem,hmac.key}`, mode 0600, owner fylume, key id
  `k-4d59e2fc34a6`. That matches the id on Aurora, and the CA fingerprint `BB:45:45:A4:…:A9:14` matches too.

## Limitations (honest)
- **Shared kernel.** Agents share the kernel with Aurora; there is no gVisor or VM. A kernel exploit is out of scope for
  this layer.
- **Spark sandbox backend.**
  - Its live path (real docker) was not exercised here; only unit tests with a fake `sandbox_svc.run`.
  - Exec records are kept in memory, so they show `lost` after a Semechka restart.
  - There is no live output.
- **Browser.** Only one page per browser session.
- **Restart window.** After a workhost restart the port opens only once start-up reconcile is done (about 3 s). A
  request in that window gets connection refused; the client retries GETs only.
- **Image pins.** `LOCK.env` holds the digests of exactly the images that were pulled and built. The next build pulls by
  those digests; that pinned rebuild has not run yet.
- **Disk watchdog.** It measures `/mnt/storage`, not `/` (98% full; the setup put nothing there beyond the apt packages).
- **IPv6.** The blocked IPv6 sets are loaded, but Aurora showed no global IPv6 route, so no IPv6 probe was meaningful.

## Integration notes
- **Spark settings.** On the Spark, set `work2.exec_url=https://192.168.20.98:8871`,
  `work2.exec_ca_file=/home/fylume/semechka-deploy/secrets/workhost/ca.pem`,
  `work2.exec_key_file=/home/fylume/semechka-deploy/secrets/workhost/hmac.key` and `work2.instance=salted` (or
  `staging`/`roasted`). No Spark service was changed.
- **Tool output.** Use `exec_handle = "aurora:<exec_id>"`. After a restart, re-attach with
  `exec_events(exec_id, offset=<saved next>)`, or call `exec()` with the same `idempotency_key` (it returns the same id).
- **Errors.** `ExecRefused.code` values: `capacity` (retry later, Retry-After 30), `quota_exceeded`, `disk_low`,
  `egress_unavailable`, `template_unavailable`, `not_found`, `bad_request`, `idempotency_conflict`, and the fetch codes.
  The message is safe to show.
- **Operations.**
  - Stage the scripts with `rsync workhost/ aurora:/home/jazni/swk-stage/workhost/`, then run
    `aurora-sudo /home/jazni/swk-stage/workhost/setup/ops.sh status|logs|restart`.
  - Redeploy with `70-deploy.sh`. Rebuild images with `80-images.sh`, then `ops.sh build-status`.
  - Revoke the probe key with `probe-key.sh remove jazni`.
