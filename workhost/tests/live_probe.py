#!/usr/bin/env python3
"""Live probe of a deployed semechka-workhost (NOT a unit test: it talks to the real service and starts real containers).

Stdlib only, with its own implementation of the request signing (API.md section 1), so it also cross-checks the
service's verifier. It never prints key material: only the key id.

  live_probe.py all      --url https://192.168.20.98:8871 --ca CA.pem --key KEY   everything in section E of the brief
  live_probe.py restart-begin / restart-check  (same options + --state FILE)  exec across a service restart; the
                         restart itself is done in between by the operator (setup/ops.sh restart)
  live_probe.py spark    (same options)   the short check run from the Spark: health, signed capacity, a bad signature
                         and an unknown key are refused, one exec end to end

Exit code 0 when every check passed; each check prints one line "PASS|FAIL name: detail".
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import secrets
import ssl
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

RESULTS: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> bool:
    RESULTS.append((bool(ok), name, detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}"[:400], flush=True)
    return bool(ok)


class Client:
    def __init__(self, url: str, ca: str, key_file: str):
        self.base = url.rstrip("/")
        self.ctx = ssl.create_default_context(cafile=ca)
        with open(key_file) as f:
            self.key = bytes.fromhex(f.read().strip())
        self.kid = "k-" + hashlib.sha256(self.key).hexdigest()[:12]

    def _sign(self, method: str, path: str, query: str, body: bytes, key: bytes | None = None, ts: int | None = None):
        k = key or self.key
        t = str(ts if ts is not None else int(time.time()))
        n = secrets.token_hex(12)
        canon = "\n".join([method.upper(), path, query, t, n, hashlib.sha256(body).hexdigest()]).encode()
        return {"X-WH-Key": "k-" + hashlib.sha256(k).hexdigest()[:12], "X-WH-Ts": t, "X-WH-Nonce": n,
                "X-WH-Sig": hmac.new(k, canon, hashlib.sha256).hexdigest()}

    def raw(self, method: str, path: str, *, params: dict | None = None, body: bytes = b"", ctype: str | None = None,
            sign: bool = True, headers: dict | None = None, timeout: float = 120, key: bytes | None = None,
            tamper: bool = False):
        query = urllib.parse.urlencode(params or {})
        h = dict(headers or {})
        if ctype:
            h["Content-Type"] = ctype
        if sign:
            h.update(self._sign(method, path, query, body, key=key))
            if tamper:
                h["X-WH-Sig"] = ("0" if h["X-WH-Sig"][0] != "0" else "1") + h["X-WH-Sig"][1:]
        req = urllib.request.Request(self.base + path + (f"?{query}" if query else ""), data=body if body or method in
                                     ("POST", "PUT") else None, method=method, headers=h)
        try:
            r = urllib.request.urlopen(req, context=self.ctx, timeout=timeout)
            return r.status, dict(r.headers), r
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e

    def call(self, method: str, path: str, js: dict | None = None, **kw):
        body = json.dumps(js).encode() if js is not None else kw.pop("body", b"")
        status, headers, r = self.raw(method, path, body=body, ctype="application/json" if js is not None else kw.pop("ctype", None),
                                      **kw)
        data = r.read()
        try:
            return status, json.loads(data) if data else None, headers
        except ValueError:
            return status, data, headers

    def stream(self, xid: str, offset: int = 0, timeout: float = 300):
        """Yields (event, data, received_at) from the SSE stream until 'end'."""
        status, _, r = self.raw("GET", f"/v1/exec/{xid}/stream", params={"offset": offset} if offset else None,
                                timeout=timeout)
        if status != 200:
            raise RuntimeError(f"stream status {status}")
        ev, data = "message", None
        for line in r:
            line = line.decode().rstrip("\n")
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
            elif line == "" and data is not None:
                yield ev, data, time.time()
                if ev == "end":
                    return
                ev, data = "message", None


def wait_done(c: Client, xid: str, timeout: float = 120) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        _, st, _ = c.call("GET", f"/v1/exec/{xid}")
        if st and st.get("state") != "running":
            return st
        time.sleep(0.5)
    return st


def run(c: Client, sid: str, cmd, timeout_s: int = 120, **kw) -> dict:
    body = {"shell": cmd} if isinstance(cmd, str) else {"argv": cmd}
    status, r, _ = c.call("POST", f"/v1/sessions/{sid}/exec", {**body, "timeout_s": timeout_s, **kw})
    if status != 200:
        return {"state": "refused", "status": status, "detail": r}
    return wait_done(c, r["exec_id"], timeout_s + 30)


def session(c: Client, ws: str, **kw) -> dict:
    status, s, _ = c.call("POST", "/v1/sessions", {"workspace": ws, **kw})
    if status != 201:
        raise RuntimeError(f"session create failed: {status} {s}")
    return s


def png_size(b: bytes) -> tuple[int, int]:
    if b[:8] != b"\x89PNG\r\n\x1a\n":
        return (0, 0)
    return struct.unpack(">II", b[16:24])


# ---------------------------------------------------------------------------------------------------------------------
def probe_all(c: Client, args) -> None:
    ws = "probe-" + secrets.token_hex(4)
    st, h, _ = c.call("GET", "/health", sign=False)
    check(st == 200 and h == {"ok": True}, "health unsigned and minimal", json.dumps(h))
    st, cap, _ = c.call("GET", "/v1/capacity")
    check(st == 200 and cap["egress"] and set(cap["templates"]) >= {"work", "browser"} and cap["search"],
          "capacity", f"accepting={cap.get('accepting')} egress={cap.get('egress')} templates={cap.get('templates')} "
          f"disk_free_gb={cap.get('disk_free_gb')} problems={cap.get('problems')}")
    st, r, _ = c.call("GET", "/v1/capacity", sign=False)
    check(st == 401, "unsigned request refused", f"{st} {r}")
    st, r, _ = c.call("GET", "/v1/capacity", tamper=True)
    check(st == 401 and r["detail"]["code"] == "bad_signature", "bad signature refused", f"{st} {r['detail']['code']}")

    st, r, _ = c.call("PUT", f"/v1/workspaces/{ws}", {"instance": "probe", "quota_mb": 512})
    check(st == 200 and r["created"], "workspace created", json.dumps(r))
    try:
        _probe_files(c, ws)
        s = session(c, ws, mem_mb=1024, ttl_s=1800, labels={"probe": "live"})
        _probe_hardening(c, s)
        _probe_exec(c, s)
        _probe_memory(c, ws)
        _probe_egress(c, ws)
        _probe_browser(c, ws)
        _probe_research(c)
        if not args.skip_reaper:
            _probe_reaper(c, ws)
    finally:
        st, r, _ = c.call("DELETE", f"/v1/workspaces/{ws}", params={"force": "1"})
        check(st == 200 and r.get("deleted"), "workspace deleted with its sessions", f"{st}")


def _probe_files(c: Client, ws: str) -> None:
    data = "héllo wörld\n".encode()
    st, r, _ = c.call("PUT", f"/v1/workspaces/{ws}/file", params={"path": "notes/a.txt"}, body=data,
                      ctype="application/octet-stream")
    check(st == 200 and r["sha256"] == hashlib.sha256(data).hexdigest(), "file write", json.dumps(r))
    st, body, h = c.call("GET", f"/v1/workspaces/{ws}/file", params={"path": "/work/notes/a.txt"})
    check(st == 200 and body == data, "file read back", f"{st} size={h.get('X-WH-Size') or h.get('x-wh-size')}")
    for bad in ("../../secrets/hmac.key", "notes/../../x", "/etc/passwd"):
        st, r, _ = c.call("GET", f"/v1/workspaces/{ws}/file", params={"path": bad})
        check(st == 400, f"traversal refused ({bad})", f"{st} {r['detail']['code'] if isinstance(r, dict) else r}")
    st, r, _ = c.call("PUT", f"/v1/workspaces/{ws}/file", params={"path": "../escape.txt"}, body=b"x",
                      ctype="application/octet-stream")
    check(st == 400, "traversal write refused", f"{st}")


def _probe_hardening(c: Client, s: dict) -> None:
    sid = s["id"]
    r = run(c, sid, "id -u; id -g; grep -E '^(CapEff|NoNewPrivs|Seccomp):' /proc/self/status; "
                    "touch /usr/x 2>&1 || true; cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/memory.swap.max /sys/fs/cgroup/pids.max "
                    "2>/dev/null; mount | grep -E ' /work ' ; ls /run/user /var/run/docker.sock /run/podman 2>&1 | head -3")
    out = r.get("stdout_tail", "")
    lines = out.splitlines()
    check(lines[:2] == ["1000", "1000"], "container user is 1000 (non-root)", " ".join(lines[:2]))
    check("CapEff:\t0000000000000000" in out, "no capabilities", [ln for ln in lines if ln.startswith("CapEff")][0:1])
    check("NoNewPrivs:\t1" in out, "no-new-privileges", "")
    check("Read-only file system" in out, "read-only root filesystem", "")
    check("1073741824" in lines and "0" in lines, "memory limit 1024 MB and swap 0", "")
    check("/work" in out and "nosuid" in out, "only /work bind-mounted (nosuid,nodev)", [ln for ln in lines if " /work " in ln][:1])
    r = run(c, sid, "ln -sf /etc work-etc && ls -la work-etc")
    st, b, _ = c.call("GET", f"/v1/workspaces/{s['workspace']}/file", params={"path": "work-etc/passwd"})
    check(st in (400, 404), "symlink planted by the container is not followed", f"{st}")


def _probe_exec(c: Client, s: dict) -> None:
    sid = s["id"]
    st, r, _ = c.call("POST", f"/v1/sessions/{sid}/exec",
                      {"shell": "for i in 1 2 3 4 5; do echo line $i; sleep 0.6; done; echo err >&2; exit 7", "timeout_s": 60})
    xid = r["exec_id"]
    times, texts, end = [], [], None
    for ev, d, at in c.stream(xid):
        if ev == "output":
            times.append(at)
            texts.append(d["text"])
        elif ev == "end":
            end = d
    spread = times[-1] - times[0] if len(times) > 1 else 0
    check("".join(texts).count("line") == 5 and spread > 1.5, "exec output streams live (SSE)",
          f"{len(times)} events over {spread:.1f}s")
    check(end and end["exit_code"] == 7, "exit code reported", f"{end and end['exit_code']}")
    # resume from an offset
    first_next = None
    for ev, d, _ in c.stream(xid):
        if ev == "output":
            first_next = d["next"]
            break
    rest = [d["text"] for ev, d, _ in c.stream(xid, offset=first_next) if ev == "output"]
    check("".join(rest) == "".join(texts[1:]), "stream resumes from an offset", f"{len(rest)} records after offset {first_next}")

    # cancel: the process must be gone
    st, r, _ = c.call("POST", f"/v1/sessions/{sid}/exec",
                      {"shell": "trap '' TERM; sleep 600 & echo $! > /tmp/probe.pid; wait", "timeout_s": 900})
    xid = r["exec_id"]
    time.sleep(2)
    pid = run(c, sid, "cat /tmp/probe.pid").get("stdout_tail", "").strip()
    alive = run(c, sid, f"kill -0 {pid} && echo alive").get("stdout_tail", "")
    t0 = time.time()
    c.call("POST", f"/v1/exec/{xid}/cancel")
    stx = wait_done(c, xid, 60)
    took = time.time() - t0
    after = run(c, sid, f"kill -0 {pid} 2>/dev/null && echo alive || echo gone; ps -eo pid,args | grep -c '[s]leep 600'")
    check("alive" in alive and stx.get("cancelled") and after.get("stdout_tail", "").split()[:2] == ["gone", "0"],
          "cancel kills the process group (TERM ignored -> KILL)",
          f"exit={stx.get('exit_code')} signal={stx.get('signal')} took={took:.1f}s after={after.get('stdout_tail','').split()}")

    # idempotent re-attach
    body = {"shell": "sleep 2; echo once >> idem.txt; cat idem.txt", "idempotency_key": "probe-turn:1", "timeout_s": 30}
    _, a, _ = c.call("POST", f"/v1/sessions/{sid}/exec", body)
    _, b, _ = c.call("POST", f"/v1/sessions/{sid}/exec", body)
    wait_done(c, a["exec_id"])
    _, cc, _ = c.call("POST", f"/v1/sessions/{sid}/exec", body)
    st, conflict, _ = c.call("POST", f"/v1/sessions/{sid}/exec", {**body, "shell": "true"})
    out = wait_done(c, a["exec_id"]).get("stdout_tail")
    check(a["exec_id"] == b["exec_id"] == cc["exec_id"] and b["existing"] and out == "once\n" and st == 409,
          "idempotency key re-attaches (ran once) and refuses a different command", f"{a['exec_id']} {out!r} conflict={st}")

    # timeout
    r = run(c, sid, ["sleep", "100"], timeout_s=2)
    check(r.get("timed_out") and r.get("exit_code") == 143, "timeout enforced", f"exit={r.get('exit_code')}")


def _probe_memory(c: Client, ws: str) -> None:
    s = session(c, ws, mem_mb=256, ttl_s=600)
    r = run(c, s["id"], ["python3", "-c", "b=[]\nwhile True: b.append(bytearray(32*1024*1024))"], timeout_s=60)
    check(r.get("exit_code") == 137 and r.get("oom_killed"), "memory limit enforced (256 MB, OOM-killed)",
          f"exit={r.get('exit_code')} oom_killed={r.get('oom_killed')}")
    c.call("DELETE", f"/v1/sessions/{s['id']}")


EGRESS_SCRIPT = r"""
import socket, json, urllib.request, ssl
res = {}
for host, port in %s:
    s = socket.socket(socket.AF_INET6 if ':' in host else socket.AF_INET)
    s.settimeout(4)
    try:
        s.connect((host, port)); res[f"{host}:{port}"] = "CONNECTED"
    except Exception as e:
        res[f"{host}:{port}"] = type(e).__name__ + ":" + str(getattr(e, 'errno', ''))
    finally:
        s.close()
# UDP: a datagram always "sends" into the user-mode network; what matters is whether an answer comes back. A real DNS
# query to the LAN router must get none, the same query to a public resolver must (control).
q = bytes.fromhex("abcd01000001000000000000076578616d706c6503636f6d0000010001")
for host in ("192.168.20.1", "1.1.1.1"):
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    u.settimeout(4)
    try:
        u.sendto(q, (host, 53)); u.recvfrom(512); res[f"udp {host}:53"] = "ANSWERED"
    except Exception as e:
        res[f"udp {host}:53"] = type(e).__name__
    finally:
        u.close()
try:
    socket.getaddrinfo("example.com", 443); res["dns"] = "ok"
except Exception as e:
    res["dns"] = type(e).__name__
try:
    b = urllib.request.urlopen("https://example.com", timeout=15).read()
    res["https://example.com"] = "OK %%d bytes" %% len(b)
except Exception as e:
    res["https://example.com"] = type(e).__name__
print(json.dumps(res))
"""
BLOCKED = [("192.168.20.193", 8080), ("192.168.20.193", 22), ("192.168.20.98", 7780), ("192.168.20.98", 8871),
           ("192.168.122.1", 22), ("169.254.169.254", 80), ("127.0.0.1", 8871), ("10.0.0.1", 80), ("100.100.100.100", 80),
           ("172.17.0.1", 80)]


def _probe_egress(c: Client, ws: str) -> None:
    s = session(c, ws, network="egress", ttl_s=600)
    r = run(c, s["id"], ["python3", "-c", EGRESS_SCRIPT % repr(BLOCKED)], timeout_s=90)
    try:
        res = json.loads(r.get("stdout_tail", "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        check(False, "egress probe ran", f"{r}")
        return
    for host, port in BLOCKED:
        v = res.get(f"{host}:{port}")
        check(v != "CONNECTED", f"egress blocked {host}:{port}", v)
    check(res.get("udp 192.168.20.1:53") != "ANSWERED", "egress blocked udp 192.168.20.1:53 (DNS query, no answer)",
          res.get("udp 192.168.20.1:53"))
    check(res.get("udp 1.1.1.1:53") == "ANSWERED", "udp to a public resolver answered (control)", res.get("udp 1.1.1.1:53"))
    check(res.get("dns") == "ok", "dns resolves through the host stub", res.get("dns"))
    check(str(res.get("https://example.com", "")).startswith("OK"), "egress allowed https://example.com",
          res.get("https://example.com"))
    c.call("DELETE", f"/v1/sessions/{s['id']}")
    off = session(c, ws, ttl_s=600)
    r = run(c, off["id"], ["python3", "-c", "import urllib.request\ntry:\n urllib.request.urlopen('https://example.com',timeout=8);print('REACHED')\n"
                                                "except Exception as e: print(type(e).__name__)"], timeout_s=30)
    check("REACHED" not in r.get("stdout_tail", ""), "network=none session has no network", r.get("stdout_tail", "").strip())
    c.call("DELETE", f"/v1/sessions/{off['id']}")


def _probe_browser(c: Client, ws: str) -> None:
    s = session(c, ws, template="browser", ttl_s=900)
    sid = s["id"]
    st, r, _ = c.call("POST", f"/v1/sessions/{sid}/browser", {"action": "goto", "url": "https://example.com"}, timeout=120)
    check(st == 200 and "Example Domain" in str(r.get("title", "")), "browser goto https://example.com",
          f"{st} {r if st != 200 else {k: r.get(k) for k in ('url', 'title', 'status')}}")
    st, r, _ = c.call("POST", f"/v1/sessions/{sid}/browser", {"action": "screenshot"}, timeout=120)
    if st == 200:
        import base64
        png = base64.b64decode(r.get("screenshot_b64", ""))
        w, h = png_size(png)
        check((w, h) == (1280, 800) and len(png) <= 1_500_000, "browser screenshot PNG 1280x800 <= 1.5 MB",
              f"{w}x{h} {len(png)} bytes format={r.get('screenshot_format')}")
        if png and getattr(c, "save_dir", None):
            with open(f"{c.save_dir}/example.png", "wb") as f:
                f.write(png)
    else:
        check(False, "browser screenshot", f"{st} {r}")
    st, r, _ = c.call("POST", f"/v1/sessions/{sid}/browser", {"action": "extract"}, timeout=120)
    txt = r.get("text", "") if st == 200 else ""
    check(st == 200 and "documentation examples" in txt, "browser extract text (page body)",
          f"{st} text={txt[:70]!r} links={len(r.get('links', [])) if st == 200 else r}")
    st, r, _ = c.call("POST", f"/v1/sessions/{sid}/browser", {"action": "goto", "url": "http://192.168.20.193:8080/"}, timeout=120)
    check(st != 200 or r.get("status") in (None, 0), "browser cannot open a LAN address", f"{st} {r.get('detail', r) if isinstance(r, dict) else r}")
    st, r, _ = c.call("POST", f"/v1/sessions/{sid}/browser", {"action": "goto", "url": "file:///etc/passwd"}, timeout=60)
    check(st == 400, "browser refuses file:// URLs", f"{st}")
    c.call("DELETE", f"/v1/sessions/{sid}")


def _probe_research(c: Client) -> None:
    st, r, _ = c.call("POST", "/v1/search", {"q": "IANA example domain"}, timeout=180)
    n = len(r.get("results", [])) if st == 200 else 0
    check(st == 200 and n > 0, "search via SearXNG", f"{st} {n} results, engines={sorted({e for x in r.get('results', []) for e in x.get('engines', [x.get('engine')])})[:6] if st == 200 else r}")
    st, r, _ = c.call("POST", "/v1/fetch", {"url": "https://example.com"}, timeout=120)
    txt = r.get("text", "") if st == 200 else ""
    check(st == 200 and r.get("title") == "Example Domain" and "domain" in txt.lower() and len(r.get("bytes_sha256", "")) == 64
          and len(r.get("text_sha256", "")) == 64, "fetch page (readable text + sha256 of bytes and text)",
          f"{st} title={r.get('title') if st == 200 else r} text={txt[:70]!r} bytes_sha256={str(r.get('bytes_sha256'))[:16]}.. "
          f"text_sha256={str(r.get('text_sha256'))[:16]}..")
    pdf = "https://www.w3.org/WAI/ER/tests/xhtml/testfiles/resources/pdf/dummy.pdf"
    st, r, _ = c.call("POST", "/v1/fetch", {"url": pdf}, timeout=120)
    pages = (r.get("pdf") or {}).get("page_texts") if st == 200 else None
    check(st == 200 and r.get("content_type", "").startswith("application/pdf") and pages and "Dummy PDF" in pages[0],
          "fetch PDF (text per page)", f"{st} pages={len(pages) if pages else r}")
    st, r, _ = c.call("POST", "/v1/fetch", {"url": "http://192.168.20.193:8080/"}, timeout=60)
    check(st != 200 and isinstance(r, dict) and r["detail"]["code"] in ("blocked_address", "connect_failed"),
          "fetch refuses a LAN address", f"{st} {r['detail']['code'] if isinstance(r, dict) and 'detail' in r else r}")
    st, r, _ = c.call("POST", "/v1/fetch", {"url": "http://169.254.169.254/latest/meta-data/"}, timeout=60)
    check(st != 200, "fetch refuses the metadata address", f"{st} {r['detail']['code'] if isinstance(r, dict) and 'detail' in r else r}")
    st, r, _ = c.call("POST", "/v1/fetch", {"url": "https://example.com", "render": True}, timeout=180)
    txt = r.get("text", "") if st == 200 else ""
    check(st == 200 and r.get("rendered") is True and "domain" in txt.lower(), "rendered fetch (Chromium)",
          f"{st} rendered={r.get('rendered') if st == 200 else r} text={txt[:70]!r}")


def _probe_reaper(c: Client, ws: str) -> None:
    s = session(c, ws, ttl_s=60)
    t0 = time.time()
    state = "running"
    while time.time() - t0 < 150:
        _, v, _ = c.call("GET", f"/v1/sessions/{s['id']}")
        state = v["state"]
        if state != "running":
            break
        time.sleep(5)
    check(state == "expired" and v.get("end_reason") == "deadline", "reaper removes an expired session",
          f"state={state} after {time.time() - t0:.0f}s (ttl 60 s)")


# ---------------------------------------------------------------------------------------------------------------------
def restart_begin(c: Client, args) -> None:
    ws = "probe-restart"
    c.call("PUT", f"/v1/workspaces/{ws}", {"instance": "probe"})
    s = session(c, ws, ttl_s=900)
    st, r, _ = c.call("POST", f"/v1/sessions/{s['id']}/exec", {"shell": "for i in $(seq 1 40); do echo tick $i; sleep 1; done",
                                                               "idempotency_key": "restart-probe", "timeout_s": 120})
    time.sleep(3)
    _, stx, _ = c.call("GET", f"/v1/exec/{r['exec_id']}")
    with open(args.state, "w") as f:
        json.dump({"ws": ws, "session": s["id"], "exec": r["exec_id"], "ticks_before": stx["stdout_tail"].count("tick")}, f)
    check(stx["state"] == "running", "exec running before the restart", f"{r['exec_id']} ticks={stx['stdout_tail'].count('tick')}")


def restart_check(c: Client, args) -> None:
    with open(args.state) as f:
        s = json.load(f)
    _, stx, _ = c.call("GET", f"/v1/exec/{s['exec']}")
    check(stx["state"] == "running", "exec still running after the service restart", f"ticks so far={stx['stdout_tail'].count('tick')}")
    _, again, _ = c.call("POST", f"/v1/sessions/{s['session']}/exec", {"shell": "for i in $(seq 1 40); do echo tick $i; sleep 1; done",
                                                                      "idempotency_key": "restart-probe", "timeout_s": 120})
    check(again.get("exec_id") == s["exec"] and again.get("existing"), "re-attach by idempotency key after the restart", json.dumps(again))
    text = "".join(d["text"] for ev, d, _ in c.stream(s["exec"]) if ev == "output")
    end = wait_done(c, s["exec"])
    check(text.count("tick") == 40 and end.get("exit_code") == 0, "complete output across the restart",
          f"{text.count('tick')} ticks, exit={end.get('exit_code')}")
    c.call("DELETE", f"/v1/workspaces/{s['ws']}", params={"force": "1"})


def probe_spark(c: Client, args) -> None:
    st, h, _ = c.call("GET", "/health", sign=False)
    check(st == 200 and h == {"ok": True}, "health from this host", json.dumps(h))
    st, cap, _ = c.call("GET", "/v1/capacity")
    check(st == 200, "signed capacity from this host", f"accepting={cap.get('accepting')} templates={cap.get('templates')} egress={cap.get('egress')}")
    st, r, _ = c.call("GET", "/v1/capacity", tamper=True)
    check(st == 401 and r["detail"]["code"] == "bad_signature", "bad signature refused", f"{st} {r['detail']['code']}")
    st, r, _ = c.call("GET", "/v1/capacity", key=secrets.token_bytes(32))
    check(st == 401 and r["detail"]["code"] == "unknown_key", "unknown key refused", f"{st} {r['detail']['code']}")
    ws = "probe-spark"
    c.call("PUT", f"/v1/workspaces/{ws}", {"instance": "probe"})
    try:
        s = session(c, ws, ttl_s=300)
        r = run(c, s["id"], ["sh", "-c", "echo hello from $(id -u) on $(uname -m)"], timeout_s=30)
        check(r.get("exit_code") == 0 and "hello from 1000" in r.get("stdout_tail", ""), "exec end to end", r.get("stdout_tail", "").strip())
    finally:
        c.call("DELETE", f"/v1/workspaces/{ws}", params={"force": "1"})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["all", "restart-begin", "restart-check", "spark"])
    ap.add_argument("--url", required=True)
    ap.add_argument("--ca", required=True)
    ap.add_argument("--key", required=True)
    ap.add_argument("--state", default="restart-probe.json")
    ap.add_argument("--save-dir", default="")
    ap.add_argument("--skip-reaper", action="store_true")
    args = ap.parse_args()
    c = Client(args.url, args.ca, args.key)
    c.save_dir = args.save_dir or None
    print(f"probe {args.mode} -> {args.url} key id {c.kid}", flush=True)
    t0 = time.time()
    try:
        {"all": probe_all, "restart-begin": restart_begin, "restart-check": restart_check, "spark": probe_spark}[args.mode](c, args)
    except Exception as e:  # noqa: BLE001 - report and fail
        check(False, "probe aborted", f"{type(e).__name__}: {e}")
    bad = [n for ok, n, _ in RESULTS if not ok]
    print(f"SUMMARY {len(RESULTS) - len(bad)}/{len(RESULTS)} passed in {time.time() - t0:.0f}s" + (f"; failed: {bad}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    _ = zlib  # (stdlib only)
    sys.exit(main())
