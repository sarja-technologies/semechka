"""semechka.work.execution against a FAKE execution host (an in-process Starlette app served by uvicorn over real TLS with
a throwaway CA). The fake verifies every request signature with its own, independent implementation of workhost/API.md
section 1, so a client that signs the wrong bytes fails here. The Spark sandbox backend is tested with sandbox_svc.run
replaced by a fake (no docker in unit tests)."""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import socket
import threading
import time
from types import SimpleNamespace

import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from semechka.work import execution as E
from semechka.work.contracts import ExecUnavailable


# ---------------------------------------------------------------------------------------------------------------------------
# TLS material and the fake host
# ---------------------------------------------------------------------------------------------------------------------------

def _ca_and_cert(tmp, cn="fake-workhost"):
    now = dt.datetime.now(dt.timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"{cn} CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(minutes=5))
          .not_valid_after(now + dt.timedelta(days=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False, key_encipherment=False,
                                       data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
                                       encipher_only=False, decipher_only=False), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
          .sign(ca_key, hashes.SHA256()))       # (Python 3.13+ verifies strictly: CA key usage and key identifiers)
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])).issuer_name(ca_name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    paths = {}
    for name, data in (("ca.pem", ca.public_bytes(serialization.Encoding.PEM)),
                       ("server.pem", cert.public_bytes(serialization.Encoding.PEM)),
                       ("server.key", key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                        serialization.NoEncryption()))):
        p = tmp / f"{cn}-{name}"
        p.write_bytes(data)
        os.chmod(p, 0o600)
        paths[name] = str(p)
    return paths


class FakeHost:
    """Just enough of workhost/API.md to exercise the client. Signature check written independently of the client."""

    def __init__(self, key: bytes):
        self.key, self.kid = key, "k-" + hashlib.sha256(key).hexdigest()[:12]
        self.nonces: set[str] = set()
        self.calls: list[tuple[str, str, str]] = []
        self.files: dict[tuple[str, str], bytes] = {}
        self.workspaces: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}
        self.execs: dict[str, dict] = {}
        self.fail_next: list[int] = []          # statuses to answer with before serving normally
        self.drop_stream_once = False
        self.app = Starlette(routes=[Route("/health", self.health), Route("/v1/{rest:path}", self.v1,
                                                                            methods=["GET", "PUT", "POST", "DELETE"])])

    async def health(self, req: Request):
        return JSONResponse({"ok": True})

    def _verify(self, req: Request, body: bytes):
        h = req.headers
        try:
            ts, nonce, sig, kid = h["x-wh-ts"], h["x-wh-nonce"], h["x-wh-sig"], h["x-wh-key"]
        except KeyError:
            return "unauthorized"
        if kid != self.kid:
            return "unknown_key"
        if abs(time.time() - int(ts)) > 120:
            return "stale_request"
        raw_path = req.scope.get("raw_path", req.url.path.encode()).decode()
        query = req.scope.get("query_string", b"").decode()
        msg = f"{req.method}\n{raw_path}\n{query}\n{ts}\n{nonce}\n{hashlib.sha256(body).hexdigest()}".encode()
        if not hmac.compare_digest(hmac.new(self.key, msg, hashlib.sha256).hexdigest(), sig):
            return "bad_signature"
        if nonce in self.nonces:
            return "replayed_request"
        self.nonces.add(nonce)
        return None

    @staticmethod
    def err(status, code, message="refused"):
        return JSONResponse({"detail": {"code": code, "message": message}}, status_code=status)

    async def v1(self, req: Request):
        body = await req.body()
        bad = self._verify(req, body)
        rest = req.path_params["rest"]
        self.calls.append((req.method, rest, req.scope.get("query_string", b"").decode()))
        if bad:
            return self.err(401, bad)
        if self.fail_next:
            return self.err(self.fail_next.pop(0), "capacity", "busy")
        q = req.query_params
        j = json.loads(body) if body and req.headers.get("content-type") == "application/json" else {}
        parts = rest.split("/")
        m = req.method
        if rest == "capacity":
            return JSONResponse({"accepting": True, "egress": True, "browser": False, "search": True, "fetch": True,
                                 "templates": ["work"], "problems": []})
        if parts[0] == "workspaces":
            ws = parts[1]
            if len(parts) == 2 and m == "PUT":
                self.workspaces[ws] = j
                return JSONResponse({"id": ws, "created": True, **j})
            if len(parts) == 2 and m == "DELETE":
                self.workspaces.pop(ws, None)
                return JSONResponse({"id": ws, "deleted": True})
            if parts[2] == "file":
                path = q["path"]
                if ".." in path:
                    return self.err(400, "bad_request", "The path may not contain '..'.")
                if m == "PUT":
                    self.files[(ws, path)] = body
                    return JSONResponse({"path": path, "size": len(body), "sha256": hashlib.sha256(body).hexdigest()})
                if (ws, path) not in self.files:
                    return self.err(404, "not_found", "No such file in the workspace.")
                if m == "GET":
                    data = self.files[(ws, path)][: int(q.get("max_bytes", 2_000_000))]
                    return Response(data, media_type="application/octet-stream")
                if m == "DELETE":
                    del self.files[(ws, path)]
                    return JSONResponse({"path": path, "deleted": True, "kind": "file"})
            if parts[2] == "tree":
                return JSONResponse({"entries": [{"path": p, "kind": "file", "size": len(b), "mtime": 1.0}
                                                 for (w, p), b in self.files.items() if w == ws], "truncated": False})
            if parts[2] == "move":
                self.files[(ws, j["to"])] = self.files.pop((ws, j["from"]))
                return JSONResponse({"from": j["from"], "to": j["to"]})
        if parts[0] == "sessions" and len(parts) == 1 and m == "POST":
            sid = "s-" + secrets.token_hex(12)
            self.sessions[sid] = {**j, "id": sid, "state": "running"}
            return JSONResponse(self.sessions[sid], status_code=201)
        if parts[0] == "sessions" and len(parts) == 1 and m == "GET":
            return JSONResponse({"sessions": [s for s in self.sessions.values()
                                              if not q.get("label") or s["labels"].get(q["label"].split("=")[0]) == q["label"].split("=")[1]]})
        if parts[0] == "sessions" and len(parts) == 2 and m == "DELETE":
            if parts[1] not in self.sessions:
                return self.err(404, "not_found", "No such session.")
            self.sessions[parts[1]]["state"] = "closed"
            return JSONResponse(self.sessions[parts[1]])
        if parts[0] == "sessions" and parts[2] == "exec":
            key = j.get("idempotency_key")
            for x in self.execs.values():
                if key and x["key"] == key:
                    return JSONResponse({"exec_id": x["id"], "existing": True, "state": x["state"]})
            xid = "x-" + secrets.token_hex(12)
            lines = [f"line {i}\n" for i in range(4)]
            self.execs[xid] = {"id": xid, "key": key, "state": "running", "lines": lines, "req": j, "started": time.time(),
                               "cancelled": False}
            return JSONResponse({"exec_id": xid, "existing": False, "state": "running"})
        if parts[0] == "sessions" and parts[2] == "browser":
            return JSONResponse({"url": j.get("url"), "title": "Example Domain", "status": 200})
        if parts[0] == "exec":
            x = self.execs.get(parts[1])
            if x is None:
                return self.err(404, "not_found", "No such exec.")
            if len(parts) == 2:
                return JSONResponse({"exec_id": x["id"], "state": x["state"], "exit_code": 0 if x["state"] == "done" else None,
                                     "stdout_tail": "".join(x["lines"]) if x["state"] == "done" else "", "stderr_tail": "",
                                     "truncated": False, "started": x["started"], "ended": time.time() if x["state"] == "done" else None})
            if parts[2] == "cancel":
                x["cancelled"] = True
                return JSONResponse({"exec_id": x["id"], "state": x["state"]})
            if parts[2] == "stream":
                return StreamingResponse(self._stream(x, int(q.get("offset") or 0)), media_type="text/event-stream")
        if rest == "search":
            return JSONResponse({"query": j["q"], "results": [{"url": "https://example.com/", "title": "Example"}], "engines_failed": []})
        if rest == "fetch":
            return JSONResponse({"final_url": j["url"], "status": 200, "text": "Example Domain", "render": j["render"]})
        return self.err(404, "not_found", "no route")

    async def _stream(self, x, offset):
        # offsets in this fake are record numbers; the real host uses byte offsets (opaque to the client either way)
        for i in range(offset, len(x["lines"])):
            data = {"offset": i, "next": i + 1, "stream": "stdout", "text": x["lines"][i]}
            yield f"event: output\nid: {i + 1}\ndata: {json.dumps(data)}\n\n".encode()
            await asyncio.sleep(0.05)
            if self.drop_stream_once and i == 1:
                self.drop_stream_once = False
                return                                   # connection ends without 'end'
        x["state"] = "done"
        yield f"event: end\ndata: {json.dumps({'exec_id': x['id'], 'exit_code': 0, 'state': 'done'})}\n\n".encode()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def host(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("wh")
    key = secrets.token_bytes(32)
    keyf = tmp / "hmac.key"
    keyf.write_text(key.hex())
    os.chmod(keyf, 0o600)
    tls = _ca_and_cert(tmp)
    other = _ca_and_cert(tmp, cn="someone-else")
    fake = FakeHost(key)
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(fake.app, host="127.0.0.1", port=port, log_level="error",
                                        ssl_certfile=tls["server.pem"], ssl_keyfile=tls["server.key"]))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(200):
        if srv.started:
            break
        time.sleep(0.05)
    yield SimpleNamespace(fake=fake, url=f"https://127.0.0.1:{port}", ca=tls["ca.pem"], other_ca=other["ca.pem"], keyf=str(keyf),
                          key=key, tmp=tmp)
    srv.should_exit = True
    t.join(5)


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
        assert [f.path for f in await c.list_files("p-1")] == [odd]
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
        assert (await c.browser(sid, {"action": "goto", "url": "https://example.com"}))["title"] == "Example Domain"
        await c.close_session(sid)
        await c.close_session("s-" + "0" * 24)                  # already gone: not an error
        assert (await c.search("example", time_range="week"))["results"][0]["url"] == "https://example.com/"
        assert (await c.fetch("https://example.com", render=True))["render"] is True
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
    assert streams == ["", "offset=2"]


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
