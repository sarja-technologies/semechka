#!/usr/bin/env python3
"""Operator-side: point ONE backend row of a running Semechka instance at another address, through the admin API (audited as backend.update).

    backend_url.py <base-url> <credentials-file> <admin-email> "<backend name>" <new-url> --db <data-dir>/semechka.db [--apply]

Used to try an engine branch on staging before it reaches Roasted and Salted: staging's "Spark media engine" is moved from the shared engine
(http://127.0.0.1:8780) to a parallel one (for example http://127.0.0.1:8781) and back. Only base_url changes; name, adapter, external, enabled, the
stored API key (left untouched: not sent) and local endpoints stay as they are. Refuses while a media job of the instance is queued or running
(read from the instance's database, opened read-only).
Dry run by default. The credentials file holds `email<TAB>password` lines; it is only read, never printed. Stdlib only, run ON the Spark.
"""
import http.cookiejar
import json
import sqlite3
import sys
import urllib.error
import urllib.request


def main() -> int:
    argv = sys.argv[1:]
    db = argv[argv.index("--db") + 1] if "--db" in argv and argv.index("--db") + 1 < len(argv) else None
    args = [a for i, a in enumerate(argv) if a not in ("--apply", "--db") and not (i and argv[i - 1] == "--db")]
    if len(args) != 5 or not db:
        print(__doc__)
        return 2
    base, creds, email, name, new_url = args[0].rstrip("/"), args[1], args[2], args[3], args[4].rstrip("/")
    apply = "--apply" in sys.argv
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    csrf = ""

    def call(method, path, body=None):
        h = {"Content-Type": "application/json", "Origin": base}
        if method != "GET" and csrf:
            h["x-csrf-token"] = csrf
        r = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers=h)
        try:
            with op.open(r, timeout=60) as x:
                b = x.read()
                return json.loads(b) if b else {}
        except urllib.error.HTTPError as e:
            return {"_http": e.code, "_body": e.read()[:300].decode("utf-8", "replace")}

    pw = next((p for e, p in (ln.rstrip("\n").split("\t", 1) for ln in open(creds) if "\t" in ln and not ln.startswith("#")) if e == email), None)
    if not pw:
        print("FAIL account not found in the credentials file")
        return 1
    r = call("POST", "/api/auth/login", {"email": email, "password": pw})
    if "_http" in r:
        print(f"FAIL sign-in: HTTP {r['_http']}")
        return 1
    csrf = call("GET", "/api/me")["csrf"]
    rows = call("GET", "/api/admin/backends")
    if isinstance(rows, dict):
        print(f"FAIL list backends: {rows}")
        return 1
    b = next((x for x in rows if x["name"] == name), None)
    if not b:
        print(f"FAIL no backend named {name!r}")
        return 1
    print(f"{name} ({b['id']}, {b['adapter']}): {b['base_url']} -> {new_url}")
    if b["base_url"] == new_url:
        print("PASS already there")
        return 0
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    active = con.execute("select count(*) from media_jobs where status in ('queued', 'running')").fetchone()[0]
    con.close()
    if active:
        print(f"FAIL {active} media job(s) queued or running; wait for them")
        return 1
    if not apply:
        print("dry run: add --apply to change it")
        return 0
    body = {"name": b["name"], "adapter": b["adapter"], "base_url": new_url, "external": b["external"], "enabled": b["enabled"]}
    r = call("PUT", f"/api/admin/backends/{b['id']}", body)
    if "_http" in r or r.get("base_url") != new_url:
        print(f"FAIL update: {r}")
        return 1
    t = call("POST", f"/api/admin/backends/{b['id']}/test")
    print(f"PASS {name} now {r['base_url']}; health: {json.dumps(t)[:300]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
