# 05 - Container infrastructure and isolation (Aurora vs Spark) for Work execution

Investigator: area 5 of 8. Read-only. Measured 2026-11-30 (about 00:00 local). Worktree `semechka-work2` (branch `feature/work-overhaul` = production 0.21.0).
Nothing was installed, started, stopped or deleted. No secret files were read.

## 0. Bottom line

1. **What exists today is Spark-only, and it is good enough to keep as the Spark tier:** rootless Docker 29.6.2 under the locked account `semsbx` (uid 1001), reached by Semechka through a private 0600 relay socket owned by `fylume`. Containers run `--network none --read-only --cap-drop ALL --user 65534 no-new-privileges`, with memory/pids/CPU limits, and Spark Control already sees them (`gwork-*` appear in `spark-run --list`).
2. **That design cannot do the Work overhaul as specified.** `--network none` plus a bytes-only model socket means no web search, no browsing, no `pip`/`npm`, no browser automation, no git clone. It also has no shared project directories (per-session named volume only), no parallel subagent containers, and no "Full Workspace Access".
3. **Recommendation: put the Work execution service on Aurora first (podman rootless, plus a policy-controlled egress proxy), keep the existing Spark rootless daemon as a second, small "trusted tier" backend behind the same API.** Reasons, measured:
   - Spark is already at 68 of 121 GiB used and 96% disk, with inference, ComfyUI (38.6 GB), a Hsun training server (23.4 GB) and Yaob services resident. Every agent container competes with GPU inference for the same unified pool, and the Spark's memory forensics history (see MEMORY: bench OOM lesson) shows what happens when it is exceeded.
   - Aurora has 8 cores, 31 GB RAM (14 GB available with both VMs running), a **3.5 TB free ext4 disk at `/mnt/storage`**, a clean internet path, KVM (`/dev/kvm`, user in `kvm`), cgroup v2 with user delegation, and user namespaces enabled with a subuid range for `jazni`. Its weakness is the **root disk: 98% full, 13 GB free**, but all container data can live on `/mnt/storage` so the root disk does not have to be touched.
   - Aurora is x86_64; Spark is aarch64. Work images must be multi-arch or built twice.
4. **Decision gates before Aurora is usable (need the user / sudo, not done here):** install `podman`, `crun`, `uidmap`, `slirp4netns`/`passt` via apt (all have Ubuntu 26.04 candidates; `jazni` has no passwordless sudo); create a dedicated unprivileged account (`workrun`) rather than running agents as `jazni`; add an `nft` egress policy. gVisor `runsc` is not installed on either machine and not in apt candidates checked; treat it as a later hardening step needing a supply-chain decision.
5. Both hosts expose **no isolation stronger than a shared kernel** today. For anything beyond the user's own trusted use, the VM boundary option on Aurora (KVM, libvirt already present, **VMs aurora-linux / aurora-windows must not be touched**) is the real upgrade path; see section 7.

---

## 1. Current implementation in the repo (what the overhaul replaces or reuses)

### 1.1 Two container paths, both Spark rootless Docker

| Path | File | Container | Network | Writable | Lifecycle |
|---|---|---|---|---|---|
| One-shot code sandbox | `backend/semechka/sandbox_svc.py` (249 lines) + `sandbox/Dockerfile`, `sandbox/runner.py` (121 lines) | `docker run --rm -i` per call, image `semechka-sandbox:1` | `--network none` | tmpfs `/work` (300 MB), tmpfs `/tmp` (64 MB), nothing persistent | per call, wall-clock timeout 120 s, reaper by label |
| Work Mode session (Goose) | `backend/semechka/work_runtime.py` (1095 lines; `DockerRuntime` at ~833-1000), `goose_runtime.py`, `goose_svc.py`, `work-image/Dockerfile`, `work-image/goose/` | one long-lived container `gwork-<session>` (CMD `sleep infinity`), `docker exec -i ... goose acp` for ACP over stdio | `--network none`; model reached through bind-mounted unix socket dir `/run/llm` via `llm_forward.py` (127.0.0.1:8081) | named volume `gwork-<session>` at `/work`, read-only root, tmpfs `/tmp` | created on session start, idle stop keeps volume, `reconcile` compares containers/volumes with DB |

Key code facts:
- `sandbox_svc.py:88-102` `build_command()` is the full flag set: `--rm -i --pull never --network none --read-only`, tmpfs `/work` and `/tmp` (`noexec,nosuid,nodev`), `--user 65534:65534 --cap-drop ALL --security-opt no-new-privileges:true`, `--pids-limit`, `--memory X --memory-swap X`, `--cpus`, ulimits (`nofile`, `nproc`, `fsize`, `core=0`), `--init`, `--log-driver none`, `--stop-timeout 1`, labels `semechka.sandbox=1`, `semechka.job`, `semechka.started`.
- `sandbox_svc.py:69-74` the docker client is the plain `docker` CLI via `subprocess.run` with `DOCKER_HOST` env; **the docker CLI must exist on the Semechka host** and Semechka talks the full Docker API through it. This is the integration seam to replace with an HTTP client.
- `sandbox_svc.py:120-150` `_parse_frame` treats container stdout as hostile (token-framed JSON header + tar). Good pattern to keep.
- `sandbox_svc.py:240-249` `reap()` removes stale containers by label+age (`smx-` prefix only). `work_runtime.py` has its own reconcile for `gwork-*`.
- `work_runtime.py:866-890` builds the Work container flags (same hardening; `-v {volume}:/work`; `--cpus`, `--memory`, `--pids-limit`) and creates a volume labelled `semechka.work=<session>` and `semechka.work.instance=<instance>`.
- Settings (`settings_reg.py`): `sandbox.enabled`, `sandbox.docker_host`, `sandbox.image`, `sandbox.memory_mb` (1024), `sandbox.cpus` (2), `sandbox.timeout_s` (120), `sandbox.reserve_mb` ("memory kept free for the model engines", line ~571), `sandbox.max_concurrent` (2); `goose.docker_host` (line 840), `goose.memory_mb` 4096, `goose.cpus` 2, `goose.pids` 512, `goose.max_running_total` 4, `goose.sock_root`.
- `sandbox_svc.Limits.clamp()` (lines 51-53): platform ceiling always wins over what an agent asks for. Keep.

### 1.2 Host setup scripts (`sandbox/setup/`, all reviewed one-time, privileged)

- `1-root.sh`: installs `uidmap dbus-user-session slirp4netns docker-ce-rootless-extras acl`; creates locked sudo-less `semsbx` with subuids 300000-365535 (repo value; **on the Spark the real subuid is `semsbx:165536:65536`**, so the live host deviates from the script - UNVERIFIED which was applied when); `loginctl enable-linger`; an AppArmor profile `usr.bin.rootlesskit` (`userns`) because Ubuntu 24.04 restricts unprivileged userns; a systemd slice ceiling on `user-<uid>.slice`: `MemoryHigh=20G MemoryMax=24G MemorySwapMax=0 TasksMax=3000 CPUQuota=800% IOWeight=50`. **Verified live**: `systemctl show user-1001.slice` returns MemoryHigh 21474836480, MemoryMax 25769803776, MemorySwapMax 0, TasksMax 3000, CPUQuota 8s/s.
- `2-sbxuser.sh`: rootless dockerd with `"bridge":"none"`, `"iptables":false`, `no-new-privileges`, default ulimits, `local` log driver (5 MB x 2); socket `/home/semsbx/run/docker.sock`; an `ExecStartPost` ACL grants user `fylume` rw on the socket (hardcoded user name in the script).
- `3-service-proxy.sh` + `relay.py` (asyncio byte-for-byte unix relay, honours half-close): needed because the Semechka unit's `PrivateTmp/ProtectSystem/ProtectHome` runs it in a user namespace where `semsbx`'s uid is unmapped and `connect()` to the real socket is refused regardless of ACL. Relay socket `/run/user/<uid>/semechka-sandbox.sock` mode 0600, run as `fylume` user service. **Verified live**: `/run/user/1000/semechka-sandbox.sock` is `srw------- fylume`, `semechka-sandbox-relay.service` active.
- Docs: `docs/ENTERPRISE.md` (D6), `docs/THREAT_MODEL.md` rows 13, 14, 15, 20, 18/18 hostile probes `scripts/sandbox_probe.py`, and the VM-boundary assessment at the end of THREAT_MODEL.md.
- Honest boundary stated in docs: shared kernel, not a VM; the landing account `semsbx` holds no Semechka data. THREAT_MODEL recommends sandbox only for administrators with approval on; ordinary users or mutually distrusting orgs need a VM boundary (gVisor / Kata / Firecracker / separate machine) first. **This applies directly to the overhaul**: Full Workspace Access mode for arbitrary users needs this.

### 1.3 `WORK_MODE_GOOSE_SECURITY.md` points that constrain the new design

- Goose over `docker exec -i` stdio; container has no network; model gateway on a unix socket (key never enters container; model pinned; 2 paths only; 16 MB body cap; 4 concurrent).
- "Rootless Docker cannot restrict a networked container to one destination (in this install even `--network host` shares the real host namespace)". Reason the Spark daemon runs with `bridge: none` and `iptables: false`. **Egress allowlisting cannot be built on the existing daemon** - another reason for a new runtime.
- Section 6 item 3: systemd hardening conflicts (`PrivateTmp`, `ProtectHome`) force the socket dir under `~/semechka-deploy/goose-sock` (verified exists, `drwx--x--x`, with leftover `gwork-1678484e636342f68126` dir from Nov 10). Per-session sockets are mode 0666 (known weakness, documented).
- Section 7 lists the old custom loop to remove; `work_runtime.py` is explicitly "Keep", so the overhaul's runtime abstraction should wrap it, not rewrite it blindly.

---

## 2. Spark measurements (192.168.20.193, user `fylume`, hostname `edgexpert-7443`)

| Item | Value |
|---|---|
| Kernel / arch | 7.0.0-1019-nvidia, aarch64, Ubuntu 24.04.5 |
| CPUs | 20 |
| Memory | MemTotal 127.6 GB (121 GiB), used 68 GiB, free 11 GiB, buff/cache 43 GiB, **MemAvailable 53-56 GB** (Spark Control says 53.3 GB), swap 15 GiB total / 1 GiB used. `/proc/pressure/memory` some/full avg all 0.00 (but cumulative stall totals ~99 s are high) |
| Disk `/` | 3.7 TB, **3.4 TB used, 155 GB free, 96%** (single volume; also `/boot/efi`) |
| Who uses the memory (`spark-run --list`) | Media engine ComfyUI 38.6 GB, `hsun-srv-qwen359b-c08ded` 23.4 GB, router 0.2 GB, three Semechka instances 0.1 GB each. Stopped/blocked: Claude Spark llama, MPN Studio, SearXNG, Trinodal, Yaob C9B training/monitor, Yaob N10K/N119M, `gwork-9205...`, `gwork-cea32...` |
| Other running user services | `fylume-orchestrator`, `fylume3d` (:8850), `krano-runner`, `mpn14b-api` (:8844), `opensfield-comfyui`, `opensfield-cachetrim`, `semechka-mcp`, `semechka-media-engine` (:8780), `semechka-{staging,salted,roasted}`, `semechka-sandbox-relay`, `spark-control` (:8830) |
| Listening | 0.0.0.0: 22, 8080 (router), 8081, 8795, 8844, 8850; 192.168.20.193: 8787, 8788, 8790, 8830, 18450; 127.0.0.1: 8780, 8830, 8190, 18101, 11000 |
| Docker | system dockerd (group `docker`, `docker0` 172.17.0.1/16) AND the rootless one |
| Rootless docker | Server 29.6.2, storage driver **overlayfs**, cgroup driver **systemd**, cgroup v2, runtime `runc` only (`io.containerd.runc.v2`), Security Options `rootless` (+ cgroupns), data root `/home/semsbx/.local/share/docker`. **"WARNING: No cpuset support"** (no `--cpuset-cpus`). |
| cgroup delegation to semsbx | `user-1001.slice/cgroup.controllers = cpu io memory pids`; `subtree_control = cpu memory pids` (so `--memory`, `--cpus`, `--pids-limit` work; **io controller is available but not enabled in subtree_control, so `--device-write-bps` / blkio limits do not work**; cpuset not available) |
| Images | `python:3.12-slim` 205 MB, `semechka-goose:1` 2.52 GB, `semechka-sandbox:1` 1.39 GB, `semechka-work:1` 2.26 GB; build cache 3.9 GB (389 MB reclaimable); 2 exited `gwork-*` containers; 4 volumes (8.3 MB) |
| subuid | `semsbx:165536:65536` (differs from repo script's 300000) |
| KVM | `/dev/kvm` crw-rw----+ root:kvm with ACL granting only `fylume` rw. `semsbx` is in group `semsbx-api` only. No `runsc`, `kata`, `qemu-system-aarch64`, `firecracker`, `crun`, `podman`. Only `runc` is installed (`/usr/bin/runc`) |
| sudo | `fylume` requires a password (cannot be used non-interactively) |
| ufw | not readable without root (`ERROR: You need to be root`) - UNVERIFIED |
| `spark-run` | at `~/.local/bin/spark-run` (not on non-login ssh PATH; use full path). `--status` works |

### 2.1 Spark Control and how containers register

From `~/SPARK-WORKLOAD-POLICY.md` (rules 1-10, read in full):
- Discovery is automatic (`procscan.py` reads every process in `/proc` every 4 s; `discover.py` assigns each to one workload) - **nothing needs to register to be visible**, and `gwork-*` containers already appear as workloads (state stopped). Containers should use "the sandbox Docker daemon (reachable by Spark Control)". Containers in the system dockerd are seen only by process and can only be stopped by root.
- Admission: `spark-run --name X --mem-gib N [--max-mem-gib M] [--gpu] [--detach] [--class compute|service]` asks Spark Control, **refuses (exit 75) if the launch would leave less than 16 GB available, if the kernel reports memory stalls, or if swap > 85% full**; refuses with exit 77 if the workload is Fully Stopped (reads `policy.json` even when Spark Control is down). `--override-admission` is logged and never overrides Full Stop.
- Soft Stop / Full Stop (persistent mask file in `~/.config/systemd/user.control/` + `policy.json`); containers: restart policy set to `no`, guard stops a manual start. Control-group-based stop cannot be escaped; non-systemd double-forkers can.
- Processes of other users (including `semsbx` Docker owner) show as "external" with reason unless a Docker daemon the account can open is wired in; the relay socket owned by `fylume` is exactly that wiring.
- **Gap to resolve for the overhaul (UNVERIFIED):** whether Spark Control stops a running container via the rootless daemon API (it lists `gwork-*` as managed, so likely yes), and whether container memory is charged at admission time. Today `sandbox.reserve_mb` and `sandbox.max_concurrent` are a Semechka-internal memory-aware admission, NOT a call to Spark Control `spark-run`. The overhaul should call Spark Control admission (HTTP API behind `spark-run`, or `spark-run`-style launch) before creating each container on the Spark and carry the container name as the workload name.
- Account-wide ceiling today: 24 GiB MemoryMax, 20 GiB MemoryHigh, TasksMax 3000, CPU 800% (=8 cores of 20) for everything `semsbx` runs. This is a good safety net against OOM of Hsun/inference but is a very coarse one: 24 GiB of agent containers would still push MemAvailable from 53 GB to ~29 GB, and with page-cache pressure on unified memory that is dangerous (MEMORY: CUDA page-cache trap).

### 2.2 Spark suitability verdict

Good for: low-memory trusted tasks, code interpreter calls, anything that must see Spark-local files (Semechka data dirs, models), because Semechka itself runs there and the relay socket exists. Bad for: browser automation (Chromium 1-2 GB each), many parallel subagents, builds, long research with many tabs, dependency installs (disk 96% full, 155 GB free), and **anything needing internet or egress control**. Every byte of container RAM is taken from the same pool as GPU inference.

---

## 3. Aurora measurements (192.168.20.98 wifi / 192.168.20.115 ethernet, user `jazni`)

| Item | Value |
|---|---|
| OS / kernel / arch | Ubuntu 26.04.1 LTS, 7.0.0-43-generic, x86_64 |
| CPU / RAM | 8 cores; 31 GiB total, 16 used, 14 free/available, buff/cache 4; **no swap** |
| Load | 2.4-2.7 (uptime 5 d) |
| Who uses RAM | `qemu-system-x86` 6.1 GB (aurora-windows or linux) + 3.7 GB (the other), plasmashell, workerd, node, forgejo. libvirt VMs `aurora-linux` and `aurora-windows` running (**never touch**); shut off: freebsd, fylume-live-repair-vista01, kalat-os, netbsd, openbsd, velin-build |
| Services | forgejo, woodpecker-server, aurora-ci-sync, aurora-dash, aurora-wp-config, libvirtd/virtlogd/virtlockd, ssh, snapd, sddm (desktop session in use), NetworkManager, cups, avahi, chrony. `ufw` is **active**; nftables inactive |
| Disks | `/` nvme0n1p1 458G, **422G used, 13G free, 98%** (inodes 5%); `/mnt/storage` sda1 **3.6T ext4 rw,noatime, 108G used, 3.5T free**, owned by `jazni`, writable (verified by touch/rm of a test file); `/tmp` tmpfs 16G (3.4G used); `/dev/shm` 16G |
| Dirs on `/mnt/storage` | `documents`, `hsun` (12 subdirs, active), `isos-and-rescue` |
| cgroup | v2 (`cgroup2fs`); user@1000 delegation `cpu memory pids` (no `io`, no `cpuset`) |
| User namespaces | `kernel.unprivileged_userns_clone=1`, `user.max_user_namespaces=116069`, `kernel.apparmor_restrict_unprivileged_userns=0` (no AppArmor userns block as on Spark). `/etc/subuid`: `jazni:100000:65536` (only one entry; a new `workrun` account would need its own range via `useradd`) |
| Container runtimes installed | **none**: no podman, docker, containerd, nerdctl, runc, crun, runsc, incus, lxc/lxd. Present: `systemd-nspawn`, `virsh`, `qemu-system-x86_64`, `/dev/kvm` (user in `kvm`, `libvirt`) |
| apt candidates (Ubuntu 26.04) | podman 5.7.0, crun 1.21, uidmap 4.17.4, slirp4netns 1.3.3, passt (git 2026-01), golang-github-containers-common 0.66.0. `/etc/apparmor.d` already contains profiles named `crun`, `podman`, `rootlesskit`, `unprivileged_userns` (from the distribution's apparmor package; the binaries are not installed) |
| sudo | `jazni` is in `sudo`, but **non-interactive sudo is refused** (password needed): installing packages needs the user |
| Internet | `curl -sI https://pypi.org` and `https://registry.npmjs.org` -> HTTP/2 200 |
| Network to Spark | Aurora -> Spark TCP **open**: 22, 8787, 8788, 8790, 8830, 8080; 443 refused. Spark -> Aurora **22 open**; 2222, 8000, 9000, 18080 closed (Aurora ufw active; a service port would need an explicit rule or use ssh tunnel / Spark-initiated connect) |
| Interfaces | enp4s0 192.168.20.115 (dhcp), wlp3s0 192.168.20.98 (dhcp, **Wi-Fi**), libvirt bridges virbr0 192.168.122.1/24, virbr-ls 192.168.123.1/24, virbr-lt 192.168.124.1/24. Both LAN addresses are DHCP-assigned |

### 3.1 Aurora root disk: what could be reclaimed (candidates only, nothing deleted, all need the user's decision)

Home-directory sizes (measured with `du -xsh`): `~/builds` **90G** (only `kalat-os`), `~/velin-usb-20261027` 35G, `~/vmwork` 15G, `~/work` 14G (incl. ~6.0 GB of `node_modules` in ~20 worktrees: `semechka-*`, `semres-*`, `AgentDock-Pro`, `asm-pr7`, `unified`, `hermes-*`), `~/fylume-lab` 10G, `~/.local` 6.2G (`share` 6.2G), `~/.codex` 5.3G, `~/velin-repo` 2.7G, `~/agdc-ref-film` 2.2G, `~/ptb-lbx` 2.0G, `~/.config` 1.8G, `~/rel032..035` 1.7G each (6.8G), `~/winxfer` 1.7G, `~/hermes-webapp-build` 1.6G, `~/mf-gui` 1.4G, `~/opt` 1.3G, `~/.cache` 953M (Chrome 369M), `~/mf-work` 825M, `~/.cargo` 662M.
System: `/var/lib/ci-artifacts` **11G** (all `AgentDock-Pro`), `/var/log` 5.5G (journal 3.9G), `/var/lib/waydroid` 3.2G, `/var/lib/localci` 2.1G, `/var/lib/snapd` 1.6G, apt/cache small. `/var/lib/libvirt/images` is not readable without root (VM disks, size UNVERIFIED but VMs hold at least ~3 GB RAM each and likely tens of GB disk).

Ranked by safety (I do NOT recommend deleting without the user confirming each):
1. Move, not delete: `~/builds/kalat-os` (90G) and `~/velin-usb-20261027` (35G) to `/mnt/storage` (3.5 TB free) -> would raise root free space from 13G to about 138G. Needs the user's confirmation that these are not in use by a running VM or build.
2. `~/work/*/node_modules` ~6.0 GB (reinstallable, but other sessions/worktrees use them; check which worktrees are stale first).
3. `journalctl --vacuum-size` on the 3.9G journal (needs sudo), `/var/lib/ci-artifacts/AgentDock-Pro` retention (11G), `~/rel032..035` (6.8G, old release dirs probably), `~/.cache`.
Safe amount reclaimable without touching anything in active use: UNVERIFIED, but option 1 alone is more than enough. **Even if nothing is reclaimed, container storage should be put on `/mnt/storage`** (podman `graphroot` and `runroot`/volumes there), which makes the 98% root disk irrelevant for this feature. Caveat: podman graphroot on a non-root ext4 mount needs `overlay` with `fuse-overlayfs` or native rootless overlay (kernel 7.0 supports native rootless overlayfs; ext4 is fine). Also `/tmp` is tmpfs 16G (RAM-backed on a 31 GB machine; do not use for workspaces).

### 3.2 Aurora suitability verdict

Pros: 3.5 TB free storage, internet, 8 free-ish cores, x86_64 (most Docker images, Chromium, Playwright images exist natively), KVM for a later microVM tier, userns enabled, nothing GPU-related to disrupt. It is "the machine where builds/CI run", i.e. already a worker box.
Cons: 14 GB RAM available with two running Windows/Linux VMs (hard cap needed; no swap so OOM kills hit VMs first unless cgroup limits are set); `jazni` is the user's interactive desktop account (sddm active), so agents must never run as `jazni`; other sessions and CI (Woodpecker, Forgejo, AgentDock builds) use it; Wi-Fi and Ethernet both DHCP (IP can change; use a hostname/`aurora` ssh alias); `ufw` active; root disk 98%; no container runtime installed; needs sudo from the user.

---

## 4. Decision: which host

| Criterion | Spark | Aurora | Winner |
|---|---|---|---|
| Memory headroom without hurting inference | shared with GPU, 53 GB avail, history of OOM | separate, 14 GB avail (VMs resident), no GPU | Aurora |
| Disk | 155 GB free of 3.7 TB (96%) | 3.5 TB free on `/mnt/storage`, root 98% | Aurora (with graphroot on /mnt/storage) |
| Internet / research tools | none today; adding it breaks the "no network" isolation story | already has it | Aurora |
| Egress control feasibility | rootless daemon cannot (bridge none, iptables false); would need new netns tooling and root | rootless podman + slirp4netns/pasta + host nft; needs sudo once | Aurora |
| Proximity to Semechka data and model router | local socket / loopback | LAN hop (router :8080 open from Aurora); latency small | Spark |
| Isolation upgrade path (VM) | KVM present, aarch64, no qemu installed | KVM + qemu + libvirt present, x86_64 | Aurora |
| Already built, tested, 18/18 probes | yes | no | Spark |
| Load from other users/sessions | production Semechka, Hsun training, video | CI, two VMs, daily desktop | tie |
| Spark Control accountability | native | none (Aurora is outside Spark Control) | Spark |
| Blast radius if escape | `semsbx` on the production box with the master key and GPU | non-privileged account on a dev/CI machine holding source code and CI secrets (Forgejo/Woodpecker) | Aurora (data of lesser value to Semechka tenants) but note Aurora holds repos, SSH keys and CI secrets of the user: isolate with a dedicated account |

**Decision: both, with a clear split behind one execution API.**
- **Tier A (default, "work-host" = Aurora):** all general Work execution: shell, git, pip/npm, headless browser, PDF tooling, parallel subagents, research with egress through a filtering proxy. Persistent project workspaces on `/mnt/storage/semechka-work/`.
- **Tier B (Spark, existing `semsbx` daemon):** keep for no-network, short, low-memory, Spark-local jobs (code interpreter `sandbox_svc` calls, file conversions needing local Semechka blobs) and as the fallback if Aurora is down. New containers there must be admitted through Spark Control (below) with small `--mem-gib`.
- Do not move model inference or anything GPU-related to Aurora; the Work agents call the Spark router for models.

Fallback if the user will not grant sudo on Aurora: Tier B only, with limits (max ~2-3 concurrent containers, no browser), and a network-less feature set. State this honestly in the product ("research tools unavailable").

---

## 5. Proposed design (concrete)

### 5.1 Runtime

- **Aurora: rootless Podman 5.x with crun**, run as a dedicated locked account `workrun` (own subuid/subgid range via `useradd`, `loginctl enable-linger`, no sudo, no ssh login, not in `kvm`/`libvirt`/`docker`/`sudo` groups). Not `jazni`. Storage: `~workrun/.config/containers/storage.conf` with `graphroot=/mnt/storage/semechka-work/containers`, `driver=overlay`. Networking: `pasta` (passt) or `slirp4netns` for outbound; no published ports.
- Podman is daemonless: **there is no docker.sock to expose**. The execution service (a small Python/FastAPI process running as `workrun`, systemd user unit) calls `podman` via its own libpod API socket (`podman system service --time=0 unix://$XDG_RUNTIME_DIR/podman.sock`, mode 0600, owned by `workrun`) or the CLI, and never hands any socket path to a container. Agents get only the HTTP API surface below.
- **gVisor (`runsc`)**: not installed on either host; Spark threat model already identified it as the smallest hardening step (no KVM needed, arm64 and x86_64 builds exist). Plan it as an opt-in per-profile "high isolation" runtime (`--runtime runsc`), after a supply-chain approval and a re-run of `scripts/sandbox_probe.py`. UNVERIFIED that Chromium and Playwright work well under runsc rootless on this kernel; test first.
- **VM tier (later):** for Full Workspace Access with untrusted users, run one libvirt/QEMU microVM or cloud-hypervisor per profile on Aurora. Needs `workrun` in `kvm` (privileged decision) and must not share anything with `aurora-linux`/`aurora-windows`. Out of scope for phase one but the API should hide the backend so it can slot in.
- Image: one multi-arch work image (`semechka-work:N`) built from `work-image/Dockerfile` (Python 3.12, node, git, ripgrep, ffmpeg, poppler, build-essential, imagemagick, fonts) plus a second `semechka-browser:N` (Chromium/Playwright, larger). Built once, `--pull=never` at run, digest-pinned, scanned. The Dockerfile comments say images are built with `--network host` because the unprivileged daemon had no network; with podman + pasta a normal build works.

### 5.2 Per-task container lifecycle

- **Unit of isolation = one container per (Work Profile, Project, agent run)**, not per conversation message. A *run* (one orchestrator task) gets a long-lived "workspace container" (`sleep infinity`, like today) that tool calls `exec` into; each **subagent** that needs its own filesystem scratch gets a short-lived sibling container sharing only the project directory mount (see 5.4) and a private tmpfs.
- States: `created -> running -> idle (stopped, workspace kept) -> archived -> deleted`. Idle stop after N minutes (existing `goose.*` idle stop logic in `goose_runtime.py` is reusable); resume = `podman start`; if the container is gone, recreate from the image against the same project dir.
- Naming/labelling: `semechka.work=1`, `semechka.instance=<salted|roasted|staging>`, `semechka.profile=<id>`, `semechka.project=<id>`, `semechka.run=<id>`, `semechka.started=<epoch>`, `semechka.deadline=<epoch>`. Names derived from unguessable ids as today.
- Durable execution survives tab close and Semechka restarts because the **execution service owns the containers and run state** (SQLite or Postgres on `/mnt/storage`), not the web request. Semechka's job runner (separate area) calls `POST /runs`, then polls or consumes an event stream with a resume cursor. On execution-service restart, `reconcile()` lists labelled containers and re-attaches (extend the existing `work_runtime` reconcile pattern).

### 5.3 Resource limits (all enforceable rootless; verified on Spark what works)

- Per container: `--memory X --memory-swap X`, `--cpus N`, `--pids-limit`, `ulimit nofile/nproc/fsize/core`, read-only root, tmpfs `/tmp`, wall-clock deadline enforced by the service (kill by name), log size cap. Same values family as today (`goose.memory_mb` 4096, `cpus` 2, `pids` 512) with a browser profile at ~2-3 GB.
- Per host ceiling: a systemd slice for the account (`user-<uid>.slice`: `MemoryMax`, `MemoryHigh`, `TasksMax`, `CPUQuota`, `IOWeight`, `MemorySwapMax=0`), as the Spark does with 24 GiB / 800%. **Recommended Aurora values: MemoryMax 10 GiB, MemoryHigh 8 GiB, CPUQuota 400%, TasksMax 3000**, so that the two VMs and the desktop keep their ~14 GB. Spark: lower the account ceiling or enforce via Spark Control admission rather than a fixed 24 GiB.
- **Not available rootless here**: `--cpuset-cpus` (no cpuset delegation on either host), blkio/`--device-*-bps` (io controller not in `subtree_control` on Spark; not delegated to user@1000 on Aurora either), disk quotas per container (overlay quota needs xfs project quotas; use a size-capped loop/volume or an enforced `du` check by the service for project dirs). Plan: per-project disk quota enforced by the service (periodic `du`, hard fail on write via a size-capped tmpfs for scratch and a quota'd project directory). UNVERIFIED which is simplest on ext4 `/mnt/storage` (project quota needs `quota` mount option; not enabled: `rw,noatime`).
- Admission: host-wide semaphore on **sum of reserved memory**, queue when over budget, reading `MemAvailable` as `sandbox.reserve_mb` does today.

### 5.4 Shared project directories

- Layout on the work host: `/mnt/storage/semechka-work/<instance>/<profile>/<project>/{files,memory,out}` plus `.../runs/<run>/scratch`. Owned by `workrun`; `files` bind-mounted rw at `/work/project` into containers of that project only; `memory`/`out` mounted per policy. Nothing else is mounted (no `$HOME`, no sockets, no `/mnt/storage` parent).
- Use bind mounts with `:U`/idmap (`--userns=keep-id` or `--userns=auto`) so files created by uid 65534 inside map to `workrun` outside, and use `nosuid,nodev,noexec` where tool use allows (noexec breaks pip builds; use two mounts: data noexec, tools in `/work/.venv` on exec tmpfs).
- **Source of truth stays in Semechka**: project files and decisions are in Semechka's DB/blob store (encrypted per org). The execution host keeps a *working copy*; sync both ways through the API (`PUT/GET /projects/<id>/files` with hashes/ETags), never by mounting Semechka data. This keeps encryption-at-rest and per-tenant authorisation in one place and lets Aurora be disposable. Conflicts: last-writer detection by content hash, produce new versions (Semechka already versions workspace files).
- Symlink/hardlink escape: run a post-run scanner on the project dir (reject symlinks pointing outside, device nodes, setuid) before syncing back; reuse `_parse_frame` style path checks (`os.path.normpath`, reject `..`/absolute, regular files only).

### 5.5 Network policy

- Default for every container: `--network none` (as today). A **Research/Browser tier** gets a network namespace via pasta/slirp with outbound only through an **egress proxy on the work host** (e.g. a small filtering HTTP(S) CONNECT proxy or Squid/mitmproxy-less allow-by-domain proxy; the container's only route is to that proxy through an internal per-run bridge, DNS resolved by the proxy). Policy per profile: `none | web-readonly (allowlist/denylist + GET only?) | open-web`.
- **No LAN access**: enforce at the host with `nft` rules keyed on the `workrun` uid (`meta skuid`): drop to RFC1918, link-local (169.254.0.0/16 incl. metadata), loopback services, `192.168.122-124.0/24` libvirt bridges, and Spark `192.168.20.193`; allow only the proxy and DNS. Aurora's `ufw` is active, so rules must be added in a way that coexists (`ufw` before.rules or a dedicated nft table) - needs sudo, **UNVERIFIED** interplay with libvirt's own nft/iptables rules.
- Model access from inside a container: same bytes-only gateway idea as `llm_forward.py`, but over the authenticated API (see 5.6) rather than a per-session unix socket; the model gateway lives in Semechka on the Spark and the execution service forwards, so no router key and no LAN route to :8080 is needed in containers.
- Rootless Docker on Spark cannot do any of this; leave Tier B at `--network none`.

### 5.6 Authenticated API between Semechka (Spark) and the execution host (Aurora)

Findings: Aurora -> Spark TCP works on 22/8787/8788/8790/8830/8080; Spark -> Aurora only 22 is open (ufw active). Options ranked:
1. **mTLS HTTPS on a dedicated port (e.g. 8850-range free port) with client-certificate pinning**, plus a per-request HMAC (key id, timestamp, nonce, body hash) for replay protection. Spark holds the client cert/key in its private secrets dir; Aurora's service holds the CA/pin. Open one ufw rule: Spark IP -> that port only. Preferred for production.
2. SSH-forwarded unix/loopback socket (Spark initiates `ssh -L`/`-R` as a systemd user service with a locked key; `command=`-restricted key, `restrict`, `permitopen`): needs no new firewall port since 22 is already open, simple to bootstrap. Good for the pilot. Mind that the ssh key on Spark becomes a credential that reaches Aurora (restrict to the tunnel, `no-pty`, forced command).
3. HMAC bearer token over plain HTTP on a LAN port: not acceptable (Semechka docs already say LAN is HTTP-only unless TLS terminated).
- API shape (execution service, not Docker): `POST /v1/runs`, `GET /v1/runs/{id}` + `/events?after=<seq>` (SSE/long-poll, resumable), `POST /v1/runs/{id}/exec` (argv list only, never a shell string unless in-container), `PUT/GET /v1/projects/{id}/files/*`, `POST /v1/runs/{id}/cancel`, `GET /v1/capacity` (free memory, running count, backend health). All identifiers are opaque; every request carries `instance`, `profile`, `project`, `user`, limits, and **the service re-clamps limits** against its own ceiling (copy `Limits.clamp`). The service never accepts image names, mounts, flags, caps or networks from the caller; it holds an allowlist of image digests and profile templates. Authorisation of the person stays in Semechka; the service only checks the signed envelope.
- Secrets: the work host never holds Semechka's master key or DB. Model/router keys never leave Spark (gateway forwards).
- Failure mode: if the work host is unreachable, Semechka reports "execution host unavailable" and optionally falls back to Tier B for eligible tasks.

### 5.7 Never expose the Docker/Podman socket to agents

- No `docker.sock`/`podman.sock` bind mount or env var in any container (today: relay socket is "never mount or hand this path to a container", sandbox_svc docstring line 9).
- The execution service is a separate process that is the **only** holder of the runtime socket; agents can only call the narrow API through Semechka tools. No `docker` CLI in the work image; no Docker-in-Docker; no `--privileged`, `--cap-add`, `--device`, `--pid host`, `--userns host`, `--security-opt` relaxations accepted from the API.
- Podman has no root daemon, so there is no socket equivalent to `/var/run/docker.sock`. On Spark, keep the relay socket 0600 and the `semsbx` account locked.
- Add an automated assertion (like `test_work_goose.py` "assert every flag") that scans the final argv for forbidden flags and mounts.

### 5.8 Cleanup and recovery

- Labels + deadline on every container; reaper every 60 s removes expired/orphaned ones; startup `reconcile` between service DB and `podman ps -a --filter label=semechka.work=1`; volumes/dirs for deleted projects purged only on explicit delete (never by age alone); image prune only for unreferenced `semechka-*` tags; build cache cap.
- Disk watchdog: refuse new runs when `/mnt/storage` free < 100 GB or project quota exceeded; alert if Aurora root free < 5 GB (it is 13 GB now).
- Backups of project dirs: Semechka's own backup covers the source of truth; work dirs are reproducible working copies. Record `rollback`: `systemctl --user disable --now`, `userdel -r workrun`, delete `/mnt/storage/semechka-work`.
- Recovery after crash of Spark or Aurora: runs are durable on the execution host; Semechka resumes event polling from the last sequence; containers that were running at reboot are marked `interrupted` (processes die) and the run offered "resume from last checkpoint" (the Goose `ckpt.py` / session load path already supports `loadSession`).

### 5.9 Spark-side registration with Spark Control (Tier B and any Spark-hosted container)

- Containers go only in the **semsbx rootless daemon** (Spark Control can see and stop them via the fylume relay socket; system dockerd containers can only be stopped by root, so never use them).
- Before `docker run`, call Spark Control admission (same API `spark-run` uses; launcher refuses with exit 75 below 16 GB headroom/memory stall/swap >85% and exit 77 if Fully Stopped) with `name=gwork-<id>` or `smx-<id>`, `--mem-gib` = the container's `--memory` cap rounded up, `--class service` for session containers or `compute` for jobs. Treat 75/77 as "busy / stopped by the owner": show the person a clear message and never retry with `--override-admission`, never unmask.
- Set Docker restart policy `no` (already default for `docker run`), keep SIGTERM-friendly entrypoints (`--init`, `--stop-timeout`), no `Restart=always`.
- Keep `sandbox.reserve_mb` semantic as a second guard; add an explicit total ceiling for agent containers on the Spark (suggest <= 8 GiB total, 4 concurrent) so GPU workloads (Hsun, video) keep their memory. Lower the `user-1001.slice` MemoryMax from 24 GiB if the user wants a harder guarantee (privileged change, not done).
- Respect a Full Stop on `semechka-sandbox-relay` or `gwork-*` workloads: if blocked, stop and tell the user; do not recreate the unit. Full Stop persists across restarts.
- UNVERIFIED: whether Spark Control's catalog has graceful stop for `smx-*`/`gwork-*` names or relies on process-group stop only; add a catalog entry in `backend/spark_control/catalog.py` if you want nice names and graceful unload.

---

## 6. Recommendations for the overhaul (ordered)

1. **Introduce an `ExecutionBackend` interface** in Semechka (`create_workspace`, `exec`, `put/get file`, `cancel`, `status`, `reconcile`, `capacity`) with two implementations: `SparkRootlessDocker` (wraps existing `sandbox_svc`/`work_runtime.DockerRuntime`, adds Spark Control admission) and `RemoteExecutionHost` (HTTP client to the Aurora service). Choose per profile/policy. Do not delete `work_runtime.py`; the Goose security doc already marks it "Keep".
2. **Stop using the `docker` CLI via subprocess as the long-term seam**; it ties Semechka to local Docker and shell-outs. Keep it only inside Tier B.
3. **Ask the user for one privileged Aurora session** to: (a) install `podman crun uidmap slirp4netns passt` (apt, no third-party repos); (b) create account `workrun` + subuid range + linger; (c) create `/mnt/storage/semechka-work` owned by `workrun`; (d) add nft/ufw egress rules and one ingress rule for the Spark; (e) set a slice ceiling (MemoryMax 10 GiB, CPUQuota 400%). Everything is additive and reversible; write it as `sandbox/setup/aurora/*.sh` with the same reviewed-script style as `1-root.sh`.
4. **Reclaim root disk on Aurora regardless** (it is at 98%, 13 GB free): move `~/builds/kalat-os` (90G) and `~/velin-usb-20261027` (35G) to `/mnt/storage` after the user confirms; vacuum the 3.9G journal. This protects the VMs and CI, not just this feature.
5. **Define three permission modes at the execution layer, not in prompts**: Ask = per-call approval (existing Goose `approve`), Automatic = autonomous inside the container with the egress policy, Full Workspace Access = rw project dir + wider egress; none of them mounts host paths or sockets. The mode selects a *profile template* on the service (limits, network tier, image), so it can't be forged by the client.
6. **Publish a capacity endpoint and queue.** Orchestrator subagents must respect `max_running_total`, per-profile concurrency and the reserved-memory budget; on Aurora budget for ~8-10 GiB total, i.e. about 4 browser containers or ~8 plain ones.
7. **Make the model gateway part of the API** (forward over the authenticated channel) instead of per-session unix sockets (`goose.sock_root`, 0666 sockets documented as a weakness).
8. **Probe suite**: extend `scripts/sandbox_probe.py` (18 hostile jobs) with egress/LAN tests (reach 192.168.20.193:8080/8830, 192.168.122.1, 169.254.169.254, Forgejo/Woodpecker ports on Aurora itself, DNS), project-dir symlink escape, fork bomb, disk fill, many-container exhaustion; run it on both hosts before enabling.
9. Keep the tier-1 honest message from THREAT_MODEL: shared kernel, not a VM. Gate Full Workspace Access for non-administrators on gVisor or the VM tier.
10. **Multi-arch images**: add `--platform linux/amd64,linux/arm64` builds (or two builds) because Aurora is x86_64 and Spark aarch64; `opencv-python-headless`, Chromium and Goose binaries differ per arch. Goose v1.58.1 binary: `~/.local/bin/goose` on Spark is aarch64; fetch the x86_64 release for Aurora (UNVERIFIED it exists for the pinned version).

---

## 7. Risks / traps

- **Aurora is the user's daily/CI machine**: `jazni` runs the desktop (sddm), Forgejo/Woodpecker, ci-sync, two running VMs. Never run agents as `jazni`; never touch `aurora-linux`/`aurora-windows`; do not reconfigure libvirt networking; set cgroup ceilings so containers cannot OOM the VMs (no swap on Aurora: an OOM on 31 GB without ceilings kills a VM).
- **Aurora root disk 98%**: a podman default graphroot under `$HOME` would fill it and could break CI and VMs. Force graphroot/volumes/tmp (`TMPDIR`) onto `/mnt/storage`. Image pulls and `pip`/`npm` caches inside containers must also go to the data disk. Watch `/var/log` (5.5 GB).
- **Aurora has two LAN IPs (Wi-Fi .98, Ethernet .115), both DHCP.** The documented address may change; use the ssh host alias/DNS name and bind the API to a stable address, or use the ssh-tunnel option.
- **Aurora `ufw` is active** and Spark -> Aurora only allows 22; libvirt installs its own rules. Adding egress filtering via nft/ufw can break VM networking if done carelessly; test with the VMs off the critical path. UNVERIFIED current ruleset (needs root).
- **Spark rootless Docker cannot restrict networks** (`bridge none`, `iptables false`; "even `--network host` shares the real host namespace"). Never give a Spark container any network: it would be the host's.
- **Spark memory is the shared GPU pool.** A container limit is a ceiling, not a reservation, and page cache from file I/O also counts (MEMORY: CUDA page-cache trap, bench OOM lesson). Always keep `MemAvailable >= 16 GB` after admission and test with `--max-mem-gib` style caps. Current `semsbx` ceiling of 24 GiB is too generous relative to 53 GB available.
- **Spark root is 96% full (155 GB free)**; images and volumes under `/home/semsbx` live on it. Do not add multi-GB browser images or project dirs there without a quota. Tier-2 Diffusers cleanup in MEMORY mentions 300 GB kept pending a GPU test.
- **Hardcoded user and paths in setup scripts**: `fylume` ACL in `2-sbxuser.sh`; `/home/semsbx/run/docker.sock`; `/run/user/1000/...` in `work_image.sh` (`HOSTSOCK`). The repo's `1-root.sh` subuid range (300000) differs from the live host (165536): do not assume the repo script is the exact record of what is installed.
- **Single-user trust boundary**: `relay.py` gives the whole Docker API to `fylume`'s processes, including the Semechka service and any compromised service running as `fylume`. All three Semechka instances, ComfyUI and others run as `fylume`. A compromised Semechka instance can run arbitrary containers on the Spark with its limits. The remote execution service on Aurora with a narrow API is strictly safer.
- **Prompt-injection into execution**: egress proxy plus approval mode matters more than container flags once the web is reachable. Browsing agents will fetch hostile pages; allow downloads only into a quarantine dir, scan, do not auto-execute.
- **The one-shot sandbox uses tmpfs `/work` and cannot persist**; `work_runtime` named volumes are Docker-managed (`/home/semsbx/.local/share/docker/volumes`), invisible to Spark backups and not shareable between containers by design. Project directories need explicit host paths, which the rootless daemon can bind only from paths `semsbx` can read (it cannot read `/home/fylume`): sharing with the Semechka process needs an ACL'd directory (same trap documented for `goose-sock`).
- **gVisor and Kata**: not installed anywhere; not verified to work with Chromium rootless here. A VM boundary needs `kvm` group membership (privileged, and the Spark ACL grants `/dev/kvm` only to `fylume`).
- **Podman specifics**: pasta/slirp4netns rootless networking has limited performance and cannot do per-container egress rules by itself; `--network none` + a local proxy over a unix socket is the robust trick. `crun` AppArmor profile files exist on Aurora but the binaries do not (source of those profiles UNVERIFIED).
- **Concurrency of other sessions on Aurora** (CI, my workstation sessions): disk and CPU contention; a CPU quota of 400% leaves 4 cores. Load average already ~2.5.
- **Unverified items**: Spark ufw ruleset; Aurora ufw/nft ruleset; Aurora libvirt image sizes; whether Spark Control stops rootless-Docker containers by name at runtime (it lists them); gVisor behaviour; Goose x86_64 binary availability; ext4 project quota feasibility; MTU/throughput through pasta on Wi-Fi.

---

## 8. Evidence index (commands run, all read-only)

- Repo: `sandbox_svc.py`, `sandbox/Dockerfile`, `sandbox/setup/{README.md,1-root.sh,2-sbxuser.sh,3-service-proxy.sh,relay.py}`, `work-image/Dockerfile`, `scripts/spark/work_image.sh` (head), `docs/WORK_MODE_GOOSE_SECURITY.md`, `docs/THREAT_MODEL.md`, `docs/SECURITY.md` (grep), `settings_reg.py` (grep lines 555-575, 840-891), `work_runtime.py` (grep).
- Spark (`ssh -F ~/.ssh/config.semechka spark`): `uname -r`, `nproc`, `free -g`, `/proc/meminfo`, `df -h`, `systemctl --user list-units`, `~/.local/bin/spark-run --status/--list`, `docker info/images/ps -a/volume ls/system df` against `unix:///run/user/1000/semechka-sandbox.sock`, `systemctl show user-1001.slice`, cgroup `cgroup.controllers/subtree_control`, `getfacl /dev/kvm`, `/etc/subuid` grep, `ss -ltn`, `/proc/pressure/memory`, `~/SPARK-WORKLOAD-POLICY.md` (read in full). `ufw status` and `sudo -n` refused.
- Aurora (`ssh aurora`): `nproc`, `free -g`, `df -h`, `lsblk`, `findmnt /mnt/storage`, `sysctl` userns keys, `/etc/subuid`, `command -v` for runtimes, `apt-cache policy`, `virsh list --all`, `systemctl list-units`, `ps` by RSS, `du -xsh` (bounded), `/dev/tcp` probes both ways, `curl -sI` to pypi/npm, `ip addr/route`, `systemctl is-active ufw/nftables`. A zero-byte test file was created and removed in `/mnt/storage` solely to confirm it is writable (the only write performed anywhere). Workstation `~/.ssh/config` hosts: `aurora`, `velin-build`, `agentdock-mac`, `benmandy` (plus `spark` in `config.semechka`); **no `endo-nas` entry**.
