"""The final podman argv: built only from templates and clamped limits, checked against an allowlist."""
from pathlib import Path

import pytest

from semechka_workhost import podman as P
from semechka_workhost.config import Config

FORBIDDEN = ["--privileged", "--cap-add", "--device", "--pid", "--ipc", "--uts", "--userns=host", "--network=host",
             "--security-opt=seccomp=unconfined", "--group-add", "--env-host", "--env-file", "-p", "--publish", "--mount",
             "--volumes-from", "--sysctl", "--rootfs", "--restart", "--hooks-dir", "--runtime", "docker.sock",
             "podman.sock", "/var/run", "/run/user"]


def _argv(cfg, tmp_path, template="work", network="none", labels=None):
    ws = cfg.ws_root / "inst" / "wsid"
    ws.mkdir(parents=True, exist_ok=True)
    return P.session_argv(cfg, sid="s-" + "a" * 24, template_name=template, tpl=cfg.templates[template], ws_path=ws,
                          instance="inst", workspace="wsid", network=network, mem_mb=1024, cpus=1.5, deadline=1e9,
                          labels=labels or {"run": "wr_1"}), ws


@pytest.mark.parametrize("template,network", [("work", "none"), ("work", "egress"), ("browser", "egress")])
def test_session_argv_has_every_hardening_flag_and_nothing_forbidden(tmp_path, template, network):
    cfg = Config(root=str(tmp_path))
    argv, ws = _argv(cfg, tmp_path, template, network)
    s = " ".join(argv)
    for need in ["--cap-drop ALL", "--security-opt no-new-privileges", "--read-only", "--init", "--user 1000:1000",
                 "--pull never", "--http-proxy=false", "--memory 1024m",
                 "--memory-swap 1024m", "--cpus 1.5", "--pids-limit", "--ulimit core=0", "label semechka.work=1",
                 "label semechka.session=s-", "label semechka.deadline=", "label semechka.workspace=wsid",
                 "label semechka.instance=inst"]:
        assert need.replace("label ", "--label ") in s, need
    assert "--userns" not in argv                  # default rootless namespace: container uid 1000 is not workrun
    assert ("--network none" in s) == (network == "none")
    assert ("--network pasta:--no-map-gw" in s) == (network == "egress")
    for bad in FORBIDDEN:
        assert bad not in argv and f" {bad} " not in f" {s} ", bad
    vols = [argv[i + 1] for i, t in enumerate(argv) if t == "--volume"]
    assert vols == [f"{ws}:/work:rw,nosuid,nodev"]
    assert argv[argv.index(cfg.templates[template].image) - 1] == "/work"   # workdir, then the template image


def test_hostile_label_values_cannot_inject_flags(tmp_path):
    cfg = Config(root=str(tmp_path))
    argv, _ = _argv(cfg, tmp_path, labels={"x": "--privileged"})
    assert "--privileged" not in argv              # it is only ever the value of a --label
    assert "semechka.l.x=--privileged" in argv


@pytest.mark.parametrize("mutation", [
    lambda a: a[:2] + ["--privileged"] + a[2:],
    lambda a: a[:2] + ["--cap-add", "SYS_ADMIN"] + a[2:],
    lambda a: a[:2] + ["--volume", "/:/host"] + a[2:],
    lambda a: a[:2] + ["--volume", "/run/user/1001/podman/podman.sock:/s"] + a[2:],
    lambda a: [x.replace("none", "host") if x == "none" else x for x in a],
    lambda a: [x if x != "ALL" else "NET_RAW" for x in a],
    lambda a: [x if x != "no-new-privileges" else "seccomp=unconfined" for x in a],
    lambda a: [x if x != "1000:1000" else "0:0" for x in a],
    lambda a: [x if x != "localhost/semechka-work:1" else "docker.io/library/alpine" for x in a],
    lambda a: [x for x in a if x != "--read-only"],
    lambda a: [x if x != "never" else "always" for x in a],
    lambda a: a[:2] + ["--env", "LD_PRELOAD=/x"] + a[2:],
    lambda a: a[:2] + ["--device", "/dev/kvm"] + a[2:],
    lambda a: a[:2] + ["--pid", "host"] + a[2:],
    lambda a: a[:2] + ["--userns", "keep-id"] + a[2:],
    lambda a: a[:2] + ["--userns", "host"] + a[2:],
])
def test_assertion_rejects_every_unsafe_variant(tmp_path, mutation):
    cfg = Config(root=str(tmp_path))
    argv, ws = _argv(cfg, tmp_path)
    P.assert_session_argv(argv, cfg=cfg, ws_path=ws)  # baseline passes
    with pytest.raises(P.UnsafeArgv):
        P.assert_session_argv(mutation(list(argv)), cfg=cfg, ws_path=ws)


def test_workspace_mount_must_be_the_workspace(tmp_path):
    cfg = Config(root=str(tmp_path))
    argv, ws = _argv(cfg, tmp_path)
    other = cfg.ws_root / "inst" / "other"
    other.mkdir(parents=True)
    with pytest.raises(P.UnsafeArgv):
        P.assert_session_argv(argv, cfg=cfg, ws_path=other)


def test_research_containers_only_mount_the_socket_dir(tmp_path):
    cfg = Config(root=str(tmp_path))
    a = P.researchd_argv(cfg)
    s = P.searxng_argv(cfg)
    assert [a[i + 1] for i, t in enumerate(a) if t == "--volume"] == [f"{Path(cfg.root) / 'run' / 'research'}:/run/sr:rw,nosuid,nodev,noexec"]
    assert "--volume" not in s
    for argv in (a, s):
        assert "--cap-drop" in argv and "--read-only" in argv and "--pod" in argv and "--network" not in argv
    assert "pasta:--no-map-gw" in P.research_pod_argv(cfg) and "--userns" not in P.research_pod_argv(cfg)
    for argv in (a, s):
        u = argv[argv.index("--user") + 1]
        assert u.split(":")[0] not in ("0", "root")
    with pytest.raises(P.UnsafeArgv):
        P.assert_service_argv([x if x != cfg.searxng_user else "0:0" for x in s], cfg=cfg, image=cfg.searxng_image, volume=None)
    with pytest.raises(P.UnsafeArgv):
        P.assert_service_argv(a[:2] + ["--volume", "/:/h"] + a[2:], cfg=cfg, image=cfg.research_image,
                              volume=(Path(cfg.root) / "run" / "research", "/run/sr"))
