"""The only place podman command lines are built, and the check that they contain nothing else.

A caller of the API chooses a template name and asks for limits; it never contributes a flag, an image, a mount, a
capability or a network. `assert_session_argv` re-parses the final argv against an allowlist (not a denylist) so a
future edit that adds an unsafe flag fails loudly in tests and at run time.
"""
from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path

from .config import Config, Template

# Container uid 1000 in the account's default rootless user namespace = a subordinate host uid, never workrun itself
# (workrun holds the keys). No --userns flag is ever passed; workspace files are managed by fsd.py inside that namespace.
CONTAINER_USER = "1000:1000"
NET_NONE = "none"
NET_EGRESS = "pasta:--no-map-gw"
RESEARCH_POD = "swk-research"
SEARXNG_CTR = "swk-searxng"
RESEARCH_CTR = "swk-researchd"

# flags that take a value / flags that do not, for the session allowlist parser
_VALUE_FLAGS = {"--pull", "--name", "--hostname", "--label", "--network", "--userns", "--user", "--cap-drop", "--security-opt",
                "--tmpfs", "--shm-size", "--pids-limit", "--memory", "--memory-swap", "--cpus", "--ulimit", "--stop-timeout",
                "--log-driver", "--log-opt", "--env", "--volume", "--workdir", "--pod"}
_BOOL_FLAGS = {"-d", "--read-only", "--init", "--http-proxy=false"}
_FORBIDDEN_SUBSTRINGS = ("docker.sock", "podman.sock", "/run/user", "/var/run", "/proc", "/sys", "/dev", "privileged",
                         "seccomp", "apparmor", "unconfined", "label=disable", "systempaths", "cap-add", "--device", "=host",
                         "ns:/", "container:")
_TMPFS_TARGETS = {"/tmp", "/home/work", "/var/cache/searxng"}


class UnsafeArgv(AssertionError):
    pass


def session_container_name(sid: str) -> str:
    return f"swk-{sid}"


def session_argv(cfg: Config, *, sid: str, template_name: str, tpl: Template, ws_path: Path, instance: str, workspace: str,
                 network: str, mem_mb: int, cpus: float, deadline: float, labels: dict[str, str]) -> list[str]:
    argv = [cfg.podman, "run", "-d", "--pull", "never", "--name", session_container_name(sid), "--hostname", template_name,
            "--label", "semechka.work=1", "--label", f"semechka.instance={instance}", "--label", f"semechka.workspace={workspace}",
            "--label", f"semechka.session={sid}", "--label", f"semechka.deadline={int(deadline)}",
            "--label", f"semechka.template={template_name}", "--label", f"semechka.network={network}"]
    for k, v in sorted(labels.items()):
        argv += ["--label", f"semechka.l.{k}={v}"]
    argv += ["--network", NET_EGRESS if network == "egress" else NET_NONE,
             "--user", CONTAINER_USER,
             "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
             "--read-only",
             "--tmpfs", f"/tmp:rw,nosuid,nodev,size={tpl.tmp_mb}m,mode=1777",
             "--tmpfs", f"/home/work:rw,nosuid,nodev,size={tpl.home_mb}m,mode=0700,U",
             "--shm-size", f"{tpl.shm_mb}m",
             "--pids-limit", str(tpl.pids), "--memory", f"{mem_mb}m", "--memory-swap", f"{mem_mb}m", "--cpus", f"{cpus:g}",
             "--ulimit", "core=0", "--ulimit", "nofile=4096:4096",
             "--init", "--http-proxy=false", "--stop-timeout", "5",
             "--log-driver", "k8s-file", "--log-opt", "max-size=1mb",
             "--env", "HOME=/home/work",
             "--volume", f"{ws_path}:/work:rw,nosuid,nodev", "--workdir", "/work",
             tpl.image, *tpl.command]
    assert_session_argv(argv, cfg=cfg, ws_path=ws_path)
    return argv


def _parse(argv: list[str], start: int) -> tuple[list[tuple[str, str | None]], list[str]]:
    flags: list[tuple[str, str | None]] = []
    i = start
    while i < len(argv):
        tok = argv[i]
        if not tok.startswith("-"):
            return flags, argv[i:]
        if tok in _BOOL_FLAGS:
            flags.append((tok, None))
            i += 1
        elif tok in _VALUE_FLAGS:
            if i + 1 >= len(argv):
                raise UnsafeArgv(f"{tok} without a value")
            flags.append((tok, argv[i + 1]))
            i += 2
        else:
            raise UnsafeArgv(f"flag not allowed: {tok}")
    raise UnsafeArgv("no image")


def _common_checks(flags: list[tuple[str, str | None]], rest: list[str], images: set[str]) -> dict[str, list[str]]:
    vals: dict[str, list[str]] = {}
    for f, v in flags:
        vals.setdefault(f, []).append(v or "")
    # labels are informational (validated separately); every other flag and value is scanned for known escape hatches
    joined = " ".join(f"{f} {v or ''}" for f, v in flags if f not in ("--label", "--hostname", "--name"))
    for bad in _FORBIDDEN_SUBSTRINGS:
        if bad in joined:
            raise UnsafeArgv(f"forbidden token {bad!r}")
    for need in ("-d", "--read-only", "--http-proxy=false"):
        if need not in vals:
            raise UnsafeArgv(f"missing {need}")
    if vals.get("--pull") != ["never"]:
        raise UnsafeArgv("images must never be pulled at run time")
    if vals.get("--cap-drop") != ["ALL"]:
        raise UnsafeArgv("--cap-drop ALL is required")
    if vals.get("--security-opt") != ["no-new-privileges"]:
        raise UnsafeArgv("only --security-opt no-new-privileges is allowed")
    if len(vals.get("--memory", [])) != 1 or vals.get("--memory") != vals.get("--memory-swap"):
        raise UnsafeArgv("--memory and --memory-swap must be set and equal (no swap)")
    if len(vals.get("--pids-limit", [])) != 1:
        raise UnsafeArgv("--pids-limit is required")
    for t in vals.get("--tmpfs", []):
        if t.split(":", 1)[0] not in _TMPFS_TARGETS:
            raise UnsafeArgv(f"tmpfs target not allowed: {t}")
    for lab in vals.get("--label", []):
        if not lab.startswith("semechka.") or any(ch.isspace() for ch in lab):
            raise UnsafeArgv(f"label outside the semechka namespace: {lab}")
    for f in ("--name", "--hostname"):
        for v in vals.get(f, []):
            if not v.replace("-", "").replace("_", "").isalnum():
                raise UnsafeArgv(f"{f} must be a plain name")
    for e in vals.get("--env", []):
        if e.split("=", 1)[0] not in {"HOME"}:
            raise UnsafeArgv(f"environment variable not allowed: {e}")
    if not rest or rest[0] not in images:
        raise UnsafeArgv(f"image not allowed: {rest[:1]}")
    return vals


def assert_session_argv(argv: list[str], *, cfg: Config, ws_path: Path) -> None:
    if len(argv) < 3 or argv[0] != cfg.podman or argv[1] != "run":
        raise UnsafeArgv("not a podman run")
    flags, rest = _parse(argv, 2)
    vals = _common_checks(flags, rest, {t.image for t in cfg.templates.values()})
    if "--pod" in vals:
        raise UnsafeArgv("session containers never join a pod")
    if "--init" not in vals:
        raise UnsafeArgv("missing --init")
    if vals.get("--user") != [CONTAINER_USER] or "--userns" in vals:
        raise UnsafeArgv("the container user must be uid 1000 of the default rootless namespace (no --userns)")
    if vals.get("--network") not in ([NET_NONE], [NET_EGRESS]):
        raise UnsafeArgv("network must be none or the isolated pasta egress")
    vols = vals.get("--volume", [])
    ws_root = cfg.ws_root.resolve()
    if len(vols) != 1:
        raise UnsafeArgv("exactly one bind mount (the workspace) is allowed")
    src, dst, opts = (vols[0].split(":") + ["", ""])[:3]
    if dst != "/work" or Path(src) != ws_path or not Path(src).resolve().is_relative_to(ws_root) or "rw" not in opts.split(","):
        raise UnsafeArgv("the only bind mount must be the workspace directory at /work")
    for f in ("--volume", "--tmpfs"):
        for v in vals.get(f, []):
            if any(p in v for p in ("..", "\n")):
                raise UnsafeArgv("path tricks in a mount")


def research_pod_argv(cfg: Config) -> list[str]:
    return [cfg.podman, "pod", "create", "--name", RESEARCH_POD, "--share", "net", "--network", NET_EGRESS,
            "--label", "semechka.work=1", "--label", "semechka.role=research"]


def searxng_argv(cfg: Config) -> list[str]:
    argv = [cfg.podman, "run", "-d", "--pull", "never", "--pod", RESEARCH_POD, "--name", SEARXNG_CTR,
            "--label", "semechka.work=1", "--label", "semechka.role=searxng",
            "--user", cfg.searxng_user, "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m,mode=1777",
            "--tmpfs", "/var/cache/searxng:rw,nosuid,nodev,size=64m,mode=1777",
            "--pids-limit", "256", "--memory", f"{cfg.searxng_mem_mb}m", "--memory-swap", f"{cfg.searxng_mem_mb}m",
            "--cpus", "1", "--http-proxy=false", "--log-driver", "k8s-file", "--log-opt", "max-size=1mb",
            cfg.searxng_image]
    assert_service_argv(argv, cfg=cfg, image=cfg.searxng_image, volume=None)
    return argv


def researchd_argv(cfg: Config) -> list[str]:
    sock_dir = cfg.run_dir / "research"
    argv = [cfg.podman, "run", "-d", "--pull", "never", "--pod", RESEARCH_POD, "--name", RESEARCH_CTR,
            "--label", "semechka.work=1", "--label", "semechka.role=researchd",
            "--user", CONTAINER_USER, "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=512m,mode=1777",
            "--tmpfs", "/home/work:rw,nosuid,nodev,size=256m,mode=0700,U",
            "--shm-size", "256m", "--pids-limit", "512", "--memory", f"{cfg.research_mem_mb}m",
            "--memory-swap", f"{cfg.research_mem_mb}m", "--cpus", "2", "--init", "--http-proxy=false",
            "--log-driver", "k8s-file", "--log-opt", "max-size=1mb", "--env", "HOME=/home/work",
            "--volume", f"{sock_dir}:/run/sr:rw,nosuid,nodev,noexec",
            cfg.research_image, "python3", "-I", "/opt/semechka/researchd.py"]
    assert_service_argv(argv, cfg=cfg, image=cfg.research_image, volume=(sock_dir, "/run/sr"))
    return argv


def assert_service_argv(argv: list[str], *, cfg: Config, image: str, volume: tuple[Path, str] | None) -> None:
    if argv[0] != cfg.podman or argv[1] != "run":
        raise UnsafeArgv("not a podman run")
    flags, rest = _parse(argv, 2)
    vals = _common_checks(flags, rest, {image})
    if vals.get("--pod") != [RESEARCH_POD]:
        raise UnsafeArgv("research containers run in the research pod only")
    if "--network" in vals or "--userns" in vals:
        raise UnsafeArgv("network and user namespace come from the pod")
    users = vals.get("--user", [])
    if len(users) != 1 or users[0].split(":")[0] in ("", "0", "root"):
        raise UnsafeArgv("research containers run as a non-root user")
    vols = vals.get("--volume", [])
    if volume is None:
        if vols:
            raise UnsafeArgv("no bind mounts allowed")
    else:
        src, dst = str(volume[0]), volume[1]
        if len(vols) != 1 or vols[0].split(":")[:2] != [src, dst] or not Path(src).resolve().is_relative_to(Path(cfg.root).resolve()):
            raise UnsafeArgv("only the private socket directory may be mounted")


@dataclass
class Result:
    rc: int
    out: str
    err: str


def env(cfg: Config) -> dict[str, str]:
    e = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "TMPDIR": str(cfg.tmp_dir),
         "HOME": os.environ.get("HOME", str(Path(cfg.root) / "home"))}
    rt = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    e["XDG_RUNTIME_DIR"] = rt
    e["DBUS_SESSION_BUS_ADDRESS"] = os.environ.get("DBUS_SESSION_BUS_ADDRESS") or f"unix:path={rt}/bus"
    for k, v in os.environ.items():
        if k in ("CONTAINERS_CONF", "CONTAINERS_STORAGE_CONF", "XDG_CONFIG_HOME", "XDG_DATA_HOME") or k.startswith("WH_FAKE_"):
            e[k] = v            # WH_FAKE_*: the unit tests' fake podman only
    return e


async def run(cfg: Config, args: list[str], *, timeout: float = 60, input: bytes | None = None,
              max_out: int = 4 * 1024 * 1024) -> Result:
    """Run a fixed command line (never a shell). Output is bounded; a timeout kills the process."""
    p = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.PIPE if input is not None else asyncio.subprocess.DEVNULL,
                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env(cfg),
                                             start_new_session=True)
    try:
        out, err = await asyncio.wait_for(p.communicate(input), timeout)
    except asyncio.TimeoutError:
        try:
            p.kill()
        except ProcessLookupError:
            pass
        await p.wait()
        return Result(-9, "", "timed out")
    return Result(p.returncode if p.returncode is not None else -1, out[:max_out].decode(errors="replace"),
                  err[-8192:].decode(errors="replace"))
