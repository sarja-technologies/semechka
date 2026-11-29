"""semechka.work.execution against a FAKE execution host (an in-process Starlette app served by uvicorn over real TLS with
a throwaway CA). The fake verifies every request signature with its own, independent implementation of workhost/API.md
section 1, so a client that signs the wrong bytes fails here. The Spark sandbox backend is tested with sandbox_svc.run
replaced by a fake (no docker in unit tests)."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import secrets
import time
from types import SimpleNamespace

import pytest

from semechka.work import execution as E
from semechka.work.contracts import ExecUnavailable

from .fake_workhost import free_port, serve


# ---------------------------------------------------------------------------------------------------------------------------
# The fake host (tests/fake_workhost.py): four output lines, 0.15 s apart, for every command
# ---------------------------------------------------------------------------------------------------------------------------

def _four_lines(host, ws, shell, argv):
    return [(0.15 * i, "stdout", f"line {i}\n") for i in range(4)], 0


_free_port = free_port


@pytest.fixture(scope="module")
def host(tmp_path_factory):
    h = serve(tmp_path_factory.mktemp("wh"), caps={"browser": False}, program=_four_lines)
    yield h
    h.stop()


def client(host, **kw):
    return E.WorkhostClient(kw.get("url", host.url), kw.get("ca", host.ca), kw.get("keyf", host.keyf), "salted")


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------------------------------------------------------
# WorkhostClient
# ---------------------------------------------------------------------------------------------------------------------------

def test_signature_matches_the_workhost_definition():
    key = bytes(range(32))
    canon = b"GET\n/v1/capacity\n\n1700000000\nnnnnnnnnnnnnnnnn\n" + hashlib.sha256(b"").hexdigest().encode()
    assert E.sign(key, "get", "/v1/capacity", "", "1700000000", "n" * 16, b"") == hmac.new(key, canon, hashlib.sha256).hexdigest()


def test_full_round_trip(host):
    c = client(host)
    assert "salted" in repr(c) and host.key.hex() not in repr(c)

    async def go():
        cap = await c.capacity()
        assert cap["accepting"] and c.capabilities == {"exec", "persistent", "network", "search", "fetch"}   # no browser now
        await c.ensure_workspace("p-1", quota_mb=1024)
        assert host.fake.workspaces["p-1"] == {"instance": "salted", "quota_mb": 1024}
        sid = await c.open_session("p-1", labels={"run": "wr_1"})
        assert [s["id"] for s in await c.list_sessions(label="run=wr_1")] == [sid]
        odd = "dir with space/naïve & ünïcode?.txt"            # the query string is signed exactly as sent
        await c.write_file("p-1", odd, b"\x00\x01hello")
        assert await c.read_file("p-1", odd) == b"\x00\x01hello"
        assert [(f.path, f.kind) for f in await c.list_files("p-1")] == [("dir with space", "dir")]   # depth 1: the folder
        assert [f.path for f in await c.list_files("p-1", "dir with space")] == [odd]
        await c.move_file("p-1", odd, "b.txt")
        await c.delete_file("p-1", "b.txt")
        with pytest.raises(E.ExecRefused) as e:
            await c.read_file("p-1", "b.txt")
        assert e.value.code == "not_found" and e.value.status == 404 and isinstance(e.value, ExecUnavailable)
        xid = await c.exec(sid, shell="echo hi", timeout_s=30, idempotency_key="turn:1")
        assert await c.exec(sid, shell="echo hi", idempotency_key="turn:1") == xid
        st = await c.exec_status(xid)
        assert st.state == "running" and st.exit_code is None
        t0, times, chunks = time.monotonic(), [], []
        async for text in c.exec_stream(xid):
            chunks.append(text)
            times.append(time.monotonic() - t0)
        assert chunks == [f"line {i}\n" for i in range(4)] and times[-1] - times[0] > 0.1     # arrived over time
        st = await c.exec_status(xid)
        assert st.state == "done" and st.exit_code == 0 and st.stdout.count("line") == 4
        await c.exec_cancel(xid)
        host.fake.add_page("https://example.com", "Example Domain", "This domain is for use in examples.")
        bid = await c.open_session("p-1", template="browser", network="egress")
        assert (await c.browser(bid, {"action": "goto", "url": "https://example.com"}))["title"] == "Example Domain"
        with pytest.raises(E.ExecRefused) as e:
            await c.browser(sid, {"action": "goto", "url": "https://example.com"})           # a work session has no browser
        assert e.value.status == 400
        await c.close_session(bid)
        await c.close_session(sid)
        await c.close_session("s-" + "0" * 24)                  # already gone: not an error
        assert (await c.search("example", time_range="week"))["results"][0]["url"] == "https://example.com"
        assert (await c.fetch("https://example.com", render=True))["rendered"] is True
        await c.delete_workspace("p-1", force=True)
    run(go())
    sent = {h for h in host.fake.nonces}
    assert len(sent) == len(host.fake.calls)                       # a fresh nonce for every request


def test_stream_reconnects_from_the_last_offset(host):
    c = client(host)

    async def go():
        sid = await c.open_session("p-2")
        xid = await c.exec(sid, argv=["true"])
        host.fake.drop_stream_once = True
        evs = [e async for e in c.exec_events(xid)]
        return xid, evs
    xid, evs = run(go())
    assert [e["text"] for e in evs if "text" in e] == [f"line {i}\n" for i in range(4)]    # nothing lost, nothing twice
    assert evs[-1]["end"]["exit_code"] == 0
    streams = [q for m, r, q in host.fake.calls if r == f"exec/{xid}/stream"]
    assert streams == ["", "offset=14"]                       # byte offsets: two records of 7 bytes were delivered


def test_wrong_key_wrong_ca_and_unreachable_host(host, tmp_path):
    bad = tmp_path / "other.key"
    bad.write_text(secrets.token_hex(32))
    os.chmod(bad, 0o600)
    with pytest.raises(E.ExecRefused) as e:
        run(client(host, keyf=str(bad)).capacity())
    assert e.value.status == 401 and e.value.code == "unknown_key"
    with pytest.raises(ExecUnavailable) as e:
        run(client(host, ca=host.other_ca).capacity())
    assert "certificate" in str(e.value)
    with pytest.raises(ExecUnavailable) as e:
        run(client(host, url=f"https://127.0.0.1:{_free_port()}").capacity())
    assert "not reachable" in str(e.value)


def test_only_gets_are_retried(host):
    c = client(host)
    host.fake.fail_next = [503, 503]
    n0 = len(host.fake.calls)
    assert run(c.capacity())["accepting"]
    assert len(host.fake.calls) - n0 == 3
    host.fake.fail_next = [503]
    n0 = len(host.fake.calls)
    with pytest.raises(E.ExecRefused) as e:
        run(c.open_session("p-3"))
    assert e.value.code == "capacity" and e.value.status == 503 and len(host.fake.calls) - n0 == 1
    host.fake.fail_next = [503, 503, 503]
    with pytest.raises(E.ExecRefused):
        run(c.capacity())


def test_key_file_rules_and_no_key_in_errors(host, tmp_path):
    loose = tmp_path / "loose.key"
    loose.write_text(secrets.token_hex(32))
    os.chmod(loose, 0o644)
    with pytest.raises(ExecUnavailable) as e:
        client(host, keyf=str(loose))
    assert "chmod 600" in str(e.value)
    short = tmp_path / "short.key"
    short.write_text("abcd")
    os.chmod(short, 0o600)
    with pytest.raises(ExecUnavailable):
        client(host, keyf=str(short))
    with pytest.raises(ExecUnavailable):
        E.WorkhostClient("http://127.0.0.1:1", host.ca, host.keyf, "salted")     # plain http is refused
    with pytest.raises(ExecUnavailable):
        E.WorkhostClient(host.url, host.ca, host.keyf, "")                         # instance is required
    with pytest.raises(E.ExecRefused):
        run(client(host).read_file("../etc", "x"))                                 # ids are one path segment


# ---------------------------------------------------------------------------------------------------------------------------
# Selection and status
# ---------------------------------------------------------------------------------------------------------------------------

class _Settings:
    def __init__(self, values):
        self.values = values

    def deployment(self, s, key):
        return self.values.get(key, "")


def _st(**values):
    return SimpleNamespace(settings=_Settings(values))


def test_get_backend_selection(host):
    E._CACHE.clear()
    aurora = {"work2.exec_url": host.url, "work2.exec_ca_file": host.ca, "work2.exec_key_file": host.keyf, "work2.instance": "salted"}
    spark = {"sandbox.enabled": True, "sandbox.docker_host": "unix:///nonexistent", "sandbox.image": "x", "sandbox.memory_mb": 512,
             "sandbox.cpus": 1.0, "sandbox.timeout_s": 60, "sandbox.max_concurrent": 2}
    b = E.get_backend(_st(**aurora, **spark), None)
    assert isinstance(b, E.WorkhostClient) and E.get_backend(_st(**aurora), None) is b          # cached
    assert isinstance(E.get_backend(_st(**spark), None), E.SparkSandboxBackend)
    assert isinstance(E.get_backend(_st(**aurora, **spark, **{"work2.exec_backend": "spark"}), None), E.SparkSandboxBackend)
    with pytest.raises(ExecUnavailable):
        E.get_backend(_st(**spark, **{"work2.exec_backend": "aurora"}), None)
    with pytest.raises(ExecUnavailable):
        E.get_backend(_st(**aurora, **{"work2.exec_backend": "off"}), None)
    with pytest.raises(ExecUnavailable):
        E.get_backend(_st(), None)
    assert E.get_research(_st(**aurora), None) is b
    with pytest.raises(ExecUnavailable):
        E.get_research(_st(**spark), None)
    st = E.status(_st(**aurora), None)
    assert st["backend"] == "aurora" and st["reachable"] and st["key_id"] == b.key_id and "network" in st["capabilities"]
    assert host.key.hex() not in json.dumps(st)
    st = E.status(_st(), None)
    assert st["configured"] is False and st["problems"]


# ---------------------------------------------------------------------------------------------------------------------------
# Spark sandbox backend (sandbox_svc.run is a fake here: no docker in unit tests)
# ---------------------------------------------------------------------------------------------------------------------------

@pytest.fixture
def spark(monkeypatch):
    from semechka import sandbox_svc as SB
    from semechka import usage_svc
    calls = []

    def fake_run(host, image, spec, inputs, lim, *, job_label=""):
        calls.append((spec, lim, job_label))
        time.sleep(0.2)
        return SB.Result(exit=0, timed_out=False, seconds=0.2, stdout="42\n", stderr="", files={"out/a.txt": b"x"})
    monkeypatch.setattr(SB, "run", fake_run)
    monkeypatch.setattr(usage_svc, "mem_available_mb", lambda: 100_000)
    b = E.SparkSandboxBackend("unix:///nonexistent", "img", SB.Limits(memory_mb=512, cpus=1.0, timeout_s=60), 2, 1024)
    return b, calls


def test_spark_backend_is_honest_about_what_it_can_do(spark):
    b, calls = spark
    assert b.capabilities == {"exec"}

    async def go():
        sid = await b.open_session("ws")
        for kw in ({"shell": "ls"}, {"argv": ["bash", "-c", "ls"]}, {"argv": ["python3", "-c", "1"], "env": {"A": "1"}},
                   {"argv": ["python3", "-c", "1"], "cwd": "/tmp"}):
            with pytest.raises(E.ExecRefused):
                await b.exec(sid, **kw)
        for coro in (b.read_file("ws", "a"), b.write_file("ws", "a", b""), b.list_files("ws"), b.browser(sid, {})):
            with pytest.raises(E.ExecRefused):
                await coro
        with pytest.raises(E.ExecRefused):
            await b.open_session("ws", network="egress")
        xid = await b.exec(sid, argv=["python3", "-c", "print(6*7)"], timeout_s=10 ** 6, idempotency_key="k1")
        assert await b.exec(sid, argv=["python3", "-c", "print(6*7)"], idempotency_key="k1") == xid
        assert (await b.exec_status(xid)).state == "running"
        out = [t async for t in b.exec_stream(xid)]
        st = await b.exec_status(xid)
        assert out == ["42\n"] and st.state == "done" and st.exit_code == 0 and b.exec_files(xid) == {"out/a.txt": b"x"}
        assert (await b.exec_status("sb-unknown")).state == "lost"
        tool = await b.exec(sid, argv=["ffprobe", "-version"])
        async for _ in b.exec_stream(tool):
            pass
    run(go())
    assert calls[0][0] == {"mode": "python", "code": "print(6*7)"} and calls[0][1].timeout_s == 60     # clamped
    assert calls[1][0] == {"mode": "tool", "argv": ["ffprobe", "-version"]}
    from semechka import agent_svc
    assert 2 in agent_svc._SANDBOX_GATE                     # the agent tools' server-wide gate was used


def test_spark_backend_respects_memory_admission(spark, monkeypatch):
    b, calls = spark
    from semechka import usage_svc
    monkeypatch.setattr(usage_svc, "mem_available_mb", lambda: 100)
    orig = b._admit
    monkeypatch.setattr(b, "_admit", lambda need: orig(need, wait_s=0.1))

    async def go():
        xid = await b.exec("s", argv=["python3", "-c", "1"])
        async for _ in b.exec_stream(xid):
            pass
        return await b.exec_status(xid)
    st = run(go())
    assert st.exit_code == 125 and "short of memory" in st.stderr and not calls
