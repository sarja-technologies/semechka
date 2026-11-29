#!/usr/bin/env python3
"""TEST DOUBLE for podman (no containers). Keeps container records in a JSON file ($WH_FAKE_PODMAN_STATE) and runs the
REAL in-container wrapper images/work/xrun.py on the host for `podman exec ... xrun.py`, with /work mapped to the
container's recorded workspace directory. Only what the workhost calls is implemented."""
import fcntl
import json
import os
import secrets
import subprocess
import sys

STATE = os.environ["WH_FAKE_PODMAN_STATE"]
XRUN = os.environ["WH_FAKE_XRUN"]
IMAGES = os.environ.get("WH_FAKE_IMAGES", "localhost/semechka-work:1,localhost/semechka-browser:1").split(",")


def load():
    try:
        with open(STATE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"containers": {}}


def save(st):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, STATE)


def locked(fn):
    with open(STATE + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        return fn()


def main(a):
    if a[0] == "run":
        def do():
            st = load()
            name = a[a.index("--name") + 1]
            labels = dict(a[i + 1].split("=", 1) for i, t in enumerate(a) if t == "--label")
            vol = a[a.index("--volume") + 1].split(":")[0] if "--volume" in a else ""
            if os.environ.get("WH_FAKE_RUN_FAIL"):
                sys.stderr.write("Error: fake failure\n")
                return 125
            st["containers"][name] = {"labels": labels, "state": "running", "volume": vol, "argv": a}
            save(st)
            print(secrets.token_hex(32))
            return 0
        return locked(do)
    if a[0] == "rm":
        def do():
            st = load()
            st["containers"].pop(a[-1], None)
            save(st)
            return 0
        return locked(do)
    if a[0] == "inspect":
        c = load()["containers"].get(a[-1])
        if not c:
            return 125
        print("")
        return 0
    if a[0] == "ps":
        for name, c in load()["containers"].items():
            print(json.dumps({"Names": [name], "State": c["state"], "Labels": c["labels"]}))
        return 0
    if a[0] == "images":
        print("\n".join(IMAGES))
        return 0
    if a[0] == "pod":
        return 125 if a[1] == "inspect" else 0
    if a[0] == "exec":
        i, interactive = 1, False
        while a[i].startswith("-"):
            if a[i] == "-i":
                interactive = True
                i += 1
            else:
                i += 2
        name, cmd = a[i], a[i + 1:]
        c = load()["containers"].get(name)
        if not c or c["state"] != "running":
            sys.stderr.write(f"Error: no container with name or ID \"{name}\" found\n")
            return 125
        if cmd[:3] != ["python3", "-I", "/opt/semechka/xrun.py"]:
            sys.stderr.write("fake podman: only xrun is supported\n")
            return 127
        rest = cmd[3:]
        if rest[0] == "--signal":
            return subprocess.run([sys.executable, "-I", XRUN, *rest]).returncode
        line = sys.stdin.readline()
        spec = json.loads(line)
        cwd = spec.get("cwd", "/work")
        if cwd == "/work" or cwd.startswith("/work/"):
            spec["cwd"] = c["volume"] + cwd[len("/work"):]
        p = subprocess.Popen([sys.executable, "-I", XRUN, *rest], stdin=subprocess.PIPE)
        p.stdin.write((json.dumps(spec) + "\n").encode())
        p.stdin.close()
        return p.wait()
    sys.stderr.write(f"fake podman: unsupported {a[:2]}\n")
    return 125


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
