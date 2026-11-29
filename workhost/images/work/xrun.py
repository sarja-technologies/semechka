"""In-container exec wrapper (runs as the unprivileged container user). Started by the host supervisor through
`podman exec -i <container> python3 -I /opt/semechka/xrun.py <exec_id>`.

stdin: one JSON line {argv, env, cwd, timeout, grace}. The command gets /dev/null as stdin, its own process group, and
pipes that this wrapper copies to its own stdout/stderr, so a process that escapes the group cannot keep the host's
streams open. SIGTERM (or the wrapper's own deadline = timeout + 5 s, a backstop if the host side is gone) -> SIGTERM to
the group, SIGKILL after `grace` seconds. Whatever the group left behind is killed at the end.
Exit code: the command's, or 128+N when it died of signal N; 126/127 when it could not be started.

`xrun.py --signal <exec_id> TERM|KILL` is how the host cancels: it signals the wrapper (TERM, graceful) or the whole
group (KILL). The pid file lives in /tmp/.sx (inside this container only).
"""
import json
import os
import signal
import subprocess
import sys
import threading
import time

SX = "/tmp/.sx"
BASE_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/home/work", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
            "TERM": "dumb", "PYTHONUNBUFFERED": "1", "MPLBACKEND": "Agg", "MPLCONFIGDIR": "/tmp/mpl",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_CACHE_DIR": "/tmp/pip-cache", "npm_config_cache": "/tmp/npm-cache"}


def _pidfile(exec_id: str) -> str:
    if not exec_id.replace("-", "").isalnum():
        sys.exit(2)
    return os.path.join(SX, exec_id + ".pid")


def do_signal(exec_id: str, which: str) -> int:
    try:
        with open(_pidfile(exec_id)) as f:
            wrapper, group = (int(x) for x in f.read().split())
    except (OSError, ValueError):
        return 3
    try:
        if which == "KILL":
            try:
                os.killpg(group, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.kill(wrapper, signal.SIGKILL)
        else:
            os.kill(wrapper, signal.SIGTERM)
    except ProcessLookupError:
        return 3
    return 0


def main() -> int:
    if len(sys.argv) >= 4 and sys.argv[1] == "--signal":
        return do_signal(sys.argv[2], sys.argv[3])
    exec_id = sys.argv[1]
    spec = json.loads(sys.stdin.readline())
    os.makedirs(SX, mode=0o700, exist_ok=True)
    inherited = {k: os.environ[k] for k in ("PLAYWRIGHT_BROWSERS_PATH",) if k in os.environ}  # set by the browser image
    env = {**BASE_ENV, **inherited, **{str(k): str(v) for k, v in (spec.get("env") or {}).items()}}
    timeout, grace = float(spec["timeout"]), float(spec.get("grace", 10))
    try:
        child = subprocess.Popen(spec["argv"], cwd=spec.get("cwd") or "/work", env=env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    except FileNotFoundError as e:
        missing = "working directory" if e.filename == spec.get("cwd") else "command"
        sys.stderr.write(f"xrun: {missing} not found: {e.filename}\n")
        return 127
    except (PermissionError, NotADirectoryError, OSError) as e:
        sys.stderr.write(f"xrun: cannot run the command: {e.strerror or type(e).__name__}\n")
        return 126
    pf = _pidfile(exec_id)
    with open(pf, "w") as f:
        f.write(f"{os.getpid()} {child.pid}")
    stop = threading.Event()

    def on_term(_sig, _frm):
        stop.set()
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, on_term)

    def pump(src, dst) -> None:
        fd = dst.fileno()
        while True:
            b = src.read1(65536)
            if not b:
                return
            try:
                while b:
                    n = os.write(fd, b)
                    b = b[n:]
            except OSError:
                return
    pumps = [threading.Thread(target=pump, args=(child.stdout, sys.stdout), daemon=True),
             threading.Thread(target=pump, args=(child.stderr, sys.stderr), daemon=True)]
    for t in pumps:
        t.start()
    deadline = time.monotonic() + timeout + 5
    term_at = None
    while True:
        try:
            rc = child.wait(timeout=0.25)
            break
        except subprocess.TimeoutExpired:
            now = time.monotonic()
            if term_at is None and (stop.is_set() or now > deadline):
                term_at = now
                try:
                    os.killpg(child.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            elif term_at is not None and now > term_at + grace:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    try:  # nothing the command started in its group may outlive it
        os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    for t in pumps:
        t.join(2)
    try:
        os.unlink(pf)
    except OSError:
        pass
    return rc if rc >= 0 else 128 - rc


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)
