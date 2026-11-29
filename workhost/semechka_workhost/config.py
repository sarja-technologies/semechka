"""Service configuration. Everything security-relevant (images, ceilings, paths) lives here, never in a request.

Loaded from one JSON file (path given on the command line); every key is optional and overrides the default below.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path


@dataclass
class Template:
    image: str
    command: list[str]
    mem_default: int
    mem_min: int
    mem_max: int
    cpus_default: float
    cpus_max: float
    pids: int
    tmp_mb: int = 1024
    home_mb: int = 1024
    shm_mb: int = 64
    network_forced: str | None = None       # "egress" for the browser: a browser without network is useless


def _default_templates() -> dict[str, Template]:
    return {
        "work": Template(image="localhost/semechka-work:1", command=["sleep", "infinity"], mem_default=2048, mem_min=256,
                         mem_max=4096, cpus_default=2.0, cpus_max=2.0, pids=512),
        "browser": Template(image="localhost/semechka-browser:1", command=["python3", "-I", "/opt/semechka/browserd.py"],
                            mem_default=3072, mem_min=1024, mem_max=3072, cpus_default=2.0, cpus_max=2.0, pids=1024,
                            shm_mb=256, network_forced="egress"),
    }


@dataclass
class Config:
    root: str = "/mnt/storage/semechka-work"
    listen_host: str = "0.0.0.0"
    port: int = 8871
    tls_cert: str = ""                     # server certificate (PEM, chain)
    tls_key: str = ""                      # server private key (0600)
    key_files: list[str] = field(default_factory=list)   # HMAC key files (hex), 0600
    allowed_clients: list[str] = field(default_factory=lambda: ["192.168.20.193", "127.0.0.1", "192.168.20.98",
                                                                  "192.168.20.115"])
    podman: str = "/usr/bin/podman"
    systemd_run: str = "/usr/bin/systemd-run"
    systemctl: str = "/usr/bin/systemctl"
    python: str = sys.executable           # interpreter for the exec supervisor (the service's own venv)
    launcher: str = "systemd-run"          # "systemd-run" (production) | "fork" (tests only: supervisors die with the service)
    max_running: int = 6
    mem_budget_mb: int = 9216
    max_execs_per_session: int = 4
    max_execs_total: int = 16
    exec_timeout_default: int = 600
    exec_timeout_max: int = 7200
    exec_output_max: int = 16 * 1024 * 1024
    exec_kill_grace_s: int = 10
    ttl_min: int = 60
    ttl_max: int = 86400
    ttl_default: int = 3600
    idle_close_s: int = 1800
    quota_default_mb: int = 5120
    quota_min_mb: int = 64
    quota_max_mb: int = 51200
    disk_min_free_gb: float = 50.0
    file_max_bytes: int = 64 * 1024 * 1024
    body_max_bytes: int = 65 * 1024 * 1024
    skew_s: int = 120
    reaper_interval_s: int = 30
    closed_exec_retention_s: int = 7 * 86400
    templates: dict[str, Template] = field(default_factory=_default_templates)
    # research pod (SearXNG + research container); images are built/pinned by workhost/setup/70-build-images.sh
    research_enabled: bool = True
    searxng_image: str = "localhost/semechka-searxng:1"
    research_image: str = "localhost/semechka-research:1"
    searxng_user: str = "977:977"          # the searxng image's own unprivileged user (checked by setup/80-images.sh)
    searxng_mem_mb: int = 512
    research_mem_mb: int = 1536
    research_idle_stop_s: int = 1800
    # egress policy self-test: UDP datagrams that the nft table must refuse with EPERM (and one it must allow)
    egress_selftest_blocked: list[str] = field(default_factory=lambda: ["127.0.0.1:9", "192.168.20.1:9", "10.0.0.1:9"])
    egress_selftest_allowed: str = "127.0.0.53:53"
    require_egress_policy: bool = True     # tests set False (no nft there); production never does
    # workspace file helper (fsd.py): runs inside the rootless user namespace so it can manage files of the container user
    fs_helper_prefix: list[str] = field(default_factory=lambda: ["/usr/bin/podman", "unshare"])   # tests: []
    container_owner: str = "1000:1000"     # uid:gid inside the namespace that new workspace files get (container user)
    fs_timeout_s: int = 120
    log_level: str = "info"

    # ---- derived paths ----
    @property
    def ws_root(self) -> Path:
        return Path(self.root) / "ws"

    @property
    def state_dir(self) -> Path:
        return Path(self.root) / "state"

    @property
    def exec_dir(self) -> Path:
        return Path(self.root) / "state" / "execs"

    @property
    def run_dir(self) -> Path:
        return Path(self.root) / "run"

    @property
    def tmp_dir(self) -> Path:
        return Path(self.root) / "tmp"

    @property
    def db_path(self) -> Path:
        return self.state_dir / "workhost.db"


def load(path: str | None) -> Config:
    cfg = Config()
    if not path:
        return cfg
    raw = json.loads(Path(path).read_text())
    known = {f.name for f in fields(Config)}
    for k, v in raw.items():
        if k not in known:
            raise ValueError(f"unknown config key: {k}")
        if k == "templates":
            base = _default_templates()
            for name, t in v.items():
                cur = base.get(name)
                merged = {**(cur.__dict__ if cur else {}), **t}
                base[name] = Template(**merged)
            v = base
        setattr(cfg, k, v)
    return cfg


def ensure_dirs(cfg: Config) -> None:
    """Private directories of the service (0700). The data root itself is created by setup (owner workrun, 0750)."""
    # (run/research is made by the file helper: it belongs to the container user, see fsd.py)
    for d in (cfg.ws_root, cfg.state_dir, cfg.exec_dir, cfg.run_dir, cfg.tmp_dir):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
