"""Exec lifecycle through the API with the real supervisor (xsup) and the real in-container wrapper (xrun). Only podman
is a test double (tests/fake_podman.py), so the commands run on the test host inside the workspace directory."""
import json
import os
import struct
import time

import pytest
from conftest import make_api, new_session, sse_events, wait_for

from semechka_workhost.execs import read_records, validate_request
from semechka_workhost.paths import PathError
from semechka_workhost.xsup import utf8_cut


def _done(api, xid):
    def f():
        r = api.get(f"/v1/exec/{xid}").json()
        return r if r["state"] != "running" else None
    return wait_for(f, timeout=30)


def _gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    try:                                  # a zombie of the test process counts as gone
        return open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[0] == "Z"
    except OSError:
        return True
    return False


def test_exec_output_exit_code_and_stream_offsets(api):
    s = new_session(api)
    r = api.post(f"/v1/sessions/{s['id']}/exec", {
        "argv": ["python3", "-c", "import sys,os;print('hello');sys.stdout.flush();print('oops',file=sys.stderr);"
                 "print(os.getcwd()==os.environ.get('X_CWD_CHECK','')or os.path.basename(os.getcwd()));sys.exit(3)"],
        "env": {"X_CWD_CHECK": "none"}})
    assert r.status_code == 200, r.text
    xid = r.json()["exec_id"]
    st = _done(api, xid)
    assert st["exit_code"] == 3 and st["state"] == "done" and not st["cancelled"] and not st["timed_out"]
    assert st["stdout_tail"] == "hello\nw1\n"            # ran in /work = the workspace directory
    assert st["stderr_tail"] == "oops\n"
    ev = sse_events(api.get(f"/v1/exec/{xid}/stream").text)
    outs = [d for e, d in ev if e == "output"]
    assert "".join(d["text"] for d in outs if d["stream"] == "stdout") == "hello\nw1\n"
    assert ev[-1][0] == "end" and ev[-1][1]["exit_code"] == 3
    # resume from the first record's `next`: only what came after
    ev2 = sse_events(api.get(f"/v1/exec/{xid}/stream", params={"offset": outs[0]["next"]}).text)
    assert [d["text"] for e, d in ev2 if e == "output"] == [d["text"] for d in outs[1:]]
    ev3 = sse_events(api.request("GET", f"/v1/exec/{xid}/stream", headers={"Last-Event-ID": str(outs[-1]["next"])}).text)
    assert [e for e, _ in ev3] == ["end"]
    r = api.get(f"/v1/exec/{xid}/stream", params={"offset": 1})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "bad_offset"


def test_cancel_terminates_the_whole_group_then_kills_what_ignores_term(api, cfg):
    s = new_session(api)
    xid = api.post(f"/v1/sessions/{s['id']}/exec", {
        "shell": "trap '' TERM; sleep 300 & echo $! > child.pid; echo started; wait"}).json()["exec_id"]
    pidfile = cfg.ws_root / "inst" / "w1" / "child.pid"
    wait_for(lambda: pidfile.exists() and pidfile.read_text().strip())
    child = int(pidfile.read_text())
    assert not _gone(child)
    t0 = time.time()
    r = api.post(f"/v1/exec/{xid}/cancel")
    assert r.status_code == 200 and r.json()["state"] == "running"
    st = _done(api, xid)
    took = time.time() - t0
    assert st["cancelled"] and st["exit_code"] == 137 and st["signal"] == 9
    assert took < cfg.exec_kill_grace_s + 8, took          # TERM, grace, then KILL
    wait_for(lambda: _gone(child), timeout=5)
    assert "started" in st["stdout_tail"]


def test_cancel_of_a_cooperative_command_is_term(api):
    s = new_session(api)
    xid = api.post(f"/v1/sessions/{s['id']}/exec", {"argv": ["sleep", "300"]}).json()["exec_id"]
    time.sleep(1)
    api.post(f"/v1/exec/{xid}/cancel")
    st = _done(api, xid)
    assert st["cancelled"] and st["exit_code"] == 143 and st["signal"] == 15


def test_timeout_is_enforced(api):
    s = new_session(api)
    t0 = time.time()
    xid = api.post(f"/v1/sessions/{s['id']}/exec", {"argv": ["sleep", "60"], "timeout_s": 1}).json()["exec_id"]
    st = _done(api, xid)
    assert st["timed_out"] and not st["cancelled"] and st["exit_code"] == 143
    assert time.time() - t0 < 10


def test_idempotency_key_reattaches_and_refuses_a_different_command(api):
    s = new_session(api)
    body = {"argv": ["sh", "-c", "sleep 1; echo once >> runs.txt"], "idempotency_key": "turn-7:call-2"}
    a = api.post(f"/v1/sessions/{s['id']}/exec", body).json()
    b = api.post(f"/v1/sessions/{s['id']}/exec", body).json()
    assert a["exec_id"] == b["exec_id"] and a["existing"] is False and b["existing"] is True
    _done(api, a["exec_id"])
    c = api.post(f"/v1/sessions/{s['id']}/exec", body).json()
    assert c == {"exec_id": a["exec_id"], "existing": True, "state": "done"}
    r = api.post(f"/v1/sessions/{s['id']}/exec", {**body, "argv": ["true"]})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "idempotency_conflict"
    assert (api.svc.cfg.ws_root / "inst" / "w1" / "runs.txt").read_text() == "once\n"   # ran exactly once


def test_exec_survives_a_restart_of_the_api(cfg, key):
    with make_api(cfg, key) as api:
        s = new_session(api)
        xid = api.post(f"/v1/sessions/{s['id']}/exec", {"shell": "echo before; sleep 3; echo after"}).json()["exec_id"]
        wait_for(lambda: "before" in api.get(f"/v1/exec/{xid}").json()["stdout_tail"])
    # the first service is gone (store closed, no in-memory state); a new one finds the exec through its directory
    with make_api(cfg, key) as api2:
        st = api2.get(f"/v1/exec/{xid}").json()
        assert st["state"] == "running"
        ev = sse_events(api2.get(f"/v1/exec/{xid}/stream").text)
        assert "".join(d["text"] for e, d in ev if e == "output") == "before\nafter\n"
        assert ev[-1][1]["exit_code"] == 0


def test_supervisor_that_died_is_reported_lost(api, cfg):
    s = new_session(api)
    xid = api.post(f"/v1/sessions/{s['id']}/exec", {"argv": ["sleep", "300"]}).json()["exec_id"]
    d = cfg.exec_dir / xid
    meta = json.loads((d / "meta.json").read_text())
    os.kill(meta["pid"], 9)                                   # the supervisor, not the command
    st = wait_for(lambda: (lambda r: r if r["state"] != "running" else None)(api.get(f"/v1/exec/{xid}").json()))
    assert st["state"] == "lost"
    # cancel of a lost exec reaches into the container and kills what is left there
    assert api.post(f"/v1/exec/{xid}/cancel").json()["state"] == "lost"


def test_output_is_capped(cfg, key):
    cfg.exec_output_max = 1000
    with make_api(cfg, key) as api:
        s = new_session(api)
        xid = api.post(f"/v1/sessions/{s['id']}/exec", {"argv": ["python3", "-c", "print('x'*5000)"]}).json()["exec_id"]
        st = _done(api, xid)
        assert st["truncated"] and st["output_bytes"] == 1000 and st["exit_code"] == 0
        assert len(st["stdout_tail"]) == 1000


def test_per_session_exec_limit(cfg, key):
    cfg.max_execs_per_session = 1
    with make_api(cfg, key) as api:
        s = new_session(api)
        a = api.post(f"/v1/sessions/{s['id']}/exec", {"argv": ["sleep", "30"]}).json()
        r = api.post(f"/v1/sessions/{s['id']}/exec", {"argv": ["true"]})
        assert r.status_code == 503 and r.json()["detail"]["code"] == "capacity" and r.headers["retry-after"] == "30"
        api.post(f"/v1/exec/{a['exec_id']}/cancel")
        _done(api, a["exec_id"])


def test_closing_a_session_cancels_its_execs(api):
    s = new_session(api)
    xid = api.post(f"/v1/sessions/{s['id']}/exec", {"argv": ["sleep", "300"]}).json()["exec_id"]
    time.sleep(0.5)
    r = api.delete(f"/v1/sessions/{s['id']}")
    assert r.json()["state"] == "closed"
    st = _done(api, xid)
    assert st["cancelled"]
    r = api.post(f"/v1/sessions/{s['id']}/exec", {"argv": ["true"]})
    assert r.status_code == 409


def test_missing_command_and_cwd(api):
    s = new_session(api)
    st = _done(api, api.post(f"/v1/sessions/{s['id']}/exec", {"argv": ["no-such-binary-xyz"]}).json()["exec_id"])
    assert st["exit_code"] == 127 and "command not found" in st["stderr_tail"]
    st = _done(api, api.post(f"/v1/sessions/{s['id']}/exec", {"argv": ["true"], "cwd": "/work/nope"}).json()["exec_id"])
    assert st["exit_code"] == 127 and "working directory" in st["stderr_tail"]


@pytest.mark.parametrize("body", [
    {}, {"argv": ["a"], "shell": "b"}, {"argv": []}, {"argv": "ls"}, {"shell": "  "}, {"argv": ["a\x00"]},
    {"argv": ["ls"], "cwd": "/etc"}, {"argv": ["ls"], "cwd": "/work/../etc"}, {"argv": ["ls"], "cwd": "work"},
    {"argv": ["ls"], "env": {"1BAD": "x"}}, {"argv": ["ls"], "env": {"A": 1}}, {"argv": ["ls"], "timeout_s": 0},
    {"argv": ["ls"], "idempotency_key": "has space"},
])
def test_validate_request_rejects(cfg, body):
    with pytest.raises(PathError) as e:
        validate_request(cfg, body)
    assert e.value.status == 400


def test_validate_request_clamps_and_normalises(cfg):
    r = validate_request(cfg, {"shell": "ls", "cwd": "/work/a/../b", "timeout_s": 10 ** 9})
    assert r["argv"] == ["/bin/bash", "-c", "ls"] and r["cwd"] == "/work/b" and r["timeout"] == cfg.exec_timeout_max


def test_utf8_cut_and_record_reader(tmp_path):
    s = "aé€😀".encode()
    for n in range(len(s) + 1):
        k = utf8_cut(s[:n])
        s[:k].decode()                                    # never ends inside a character
        assert n - k <= 3
    log = tmp_path / "log"
    h = struct.Struct(">cI")
    log.write_bytes(h.pack(b"o", 3) + b"abc" + h.pack(b"e", 2) + b"de" + h.pack(b"o", 10) + b"par")   # last one partial
    recs, off = read_records(log, 0)
    assert [(a, b) for a, b, _ in recs] == [("stdout", "abc"), ("stderr", "de")] and off == 15
    assert read_records(log, off) == ([], off)
    with pytest.raises(PathError):
        read_records(log, 2)
