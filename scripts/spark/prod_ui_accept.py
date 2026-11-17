#!/usr/bin/env python3
"""Browser acceptance of a LIVE instance with a DEDICATED throwaway account (never a real user), in two halves. Run ON the Spark:

    prod_ui_accept.py setup   <salted|roasted>   refuses unless the instance is idle (no session in 15 min, no unfinished job); fingerprints the data;
                                                 creates the release-acceptance accounts; gives the test USER (only) the permissions and model grants the
                                                 browser test needs; writes nothing secret to stdout. Credentials stay in a 0600 file.
    ... run the browser test (it reads the password from that file, e.g. piped to the test machine) ...
    prod_ui_accept.py cleanup <salted|roasted>   removes the grants, restores every model's enabled flag, deletes the accounts and everything they made, and
                                                 proves the data is identical to before (users, passwords, sessions, conversations, messages, media, models, grants).
"""
import hashlib, http.cookiejar, json, os, sqlite3, subprocess, sys, time, urllib.error, urllib.request

CMD, I = sys.argv[1], sys.argv[2]
H = os.path.expanduser("~"); DATA = f"{H}/semechka-deploy/{I}/data"; PY = f"{H}/semechka-deploy/{I}/app/venv/bin/python"
PORT = {"salted": 8788, "roasted": 8787}[I]; ORG = {"salted": "Salted Test Lab", "roasted": "CMSIT Pilot"}[I]; BASE = f"http://192.168.20.193:{PORT}"
CRED = f"{H}/semechka-deploy/secrets/{I}-accept-credentials.txt"; OUT = f"{H}/imajutsu-bench/ui-accept-{I}"; os.makedirs(OUT, exist_ok=True)
EMAIL = "release-acceptance-user@accept.invalid"; STATE = f"{OUT}/state.json"
# what the browser test needs, by what the instance has: (kind, alias candidates in preference order)
WANT = [("chat", ["huihui-qwen3.8-27b-abliterated@Q6_K"]), ("image", ["flux2-klein-4b"]), ("video", ["wan2.2-ti2v-5b", "Clip"])]
PERMS = ["mode.image", "mode.video"]


def fp():
    c = sqlite3.connect(f"file:{DATA}/semechka.db?mode=ro", uri=True, timeout=10)
    h = lambda q: hashlib.sha256(json.dumps(c.execute(q).fetchall(), default=str).encode()).hexdigest()[:12]
    d = {t: c.execute(f"select count(*) from {t}").fetchone()[0] for t in ("users", "sessions", "conversations", "messages", "media_assets", "media_jobs", "org_members", "user_roles", "user_overrides")}
    d.update(users=h("select id,email,status,password_hash from users order by id"), sessions=h("select id_hash,user_id,expires_at from sessions order by id_hash"),
             models=h("select id,backend_id,real_id,alias,enabled,available from models order by id"), grants=h("select * from model_grants order by id"),
             convs=h("select id,user_id from conversations order by id"), assets=h("select id,user_id from media_assets order by id"))
    c.close(); return d


def idle():
    c = sqlite3.connect(f"file:{DATA}/semechka.db?mode=ro", uri=True); now = time.time()
    n = c.execute("select count(*) from sessions where last_seen > ?", (now - 900,)).fetchone()[0]
    j = c.execute("select count(*) from media_jobs where status not in ('completed','failed','cancelled')").fetchone()[0]
    w = c.execute("select count(*) from work_goose_sessions where current_turn_id is not null and deleted_at is null").fetchone()[0]
    return n == 0 and j == 0 and w == 0, n, j, w


def me_after_login():
    pw = dict(l.split("\t", 1) for l in open(CRED).read().splitlines() if "\t" in l and not l.startswith("#"))[EMAIL].strip()
    jar = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    def call(m, p, body=None):
        r = urllib.request.Request(BASE + p, method=m, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json", "Origin": BASE})
        return json.loads(op.open(r, timeout=60).read() or b"{}")
    call("POST", "/api/auth/login", {"email": EMAIL, "password": pw}); me = call("GET", "/api/me")
    return me["ui"], {k: [m["alias"] for m in call("GET", f"/api/media/options?kind={k}").get("models", [])] for k in ("image", "video")}, [m["alias"] for m in (lambda r: r if isinstance(r, list) else r.get("models", r.get("items", [])))(call("GET", "/api/chat/models"))]


if CMD == "setup":
    ok, n, j, w = idle(); print(f"{I} idle: {ok} (sessions<15min={n}, unfinished media jobs={j}, work turns={w})")
    if not ok: sys.exit("not idle: refusing to touch production")
    before = fp(); json.dump({"before": before, "models": [], "grant_rows": []}, open(STATE, "w")); print("fingerprint saved")
    subprocess.run([PY, "-I", f"{H}/semechka-scripts/accept_accounts.py", "create", "--data", DATA, "--org", ORG, "--creds", CRED], check=True, stdout=subprocess.DEVNULL)
    st = json.load(open(STATE)); cx = sqlite3.connect(f"{DATA}/semechka.db", timeout=30); cx.execute("pragma busy_timeout=30000")
    uid = cx.execute("select id from users where email=?", (EMAIL,)).fetchone()[0]
    row = cx.execute("select 1 from user_overrides where user_id=?", (uid,)).fetchone()
    if row: cx.execute("update user_overrides set grants=? where user_id=?", (json.dumps(PERMS), uid))
    else: cx.execute("insert into user_overrides(user_id,grants,denies) values(?,?,?)", (uid, json.dumps(PERMS), json.dumps([])))
    for kind, aliases in WANT:
        r = None
        for a in aliases:
            r = cx.execute("select id,enabled,alias from models where alias=? and available=1" + (" and backend_id in (select id from backends where adapter='spark-media')" if kind != "chat" else ""), (a,)).fetchone()
            if r: break
        if not r: print(f"no {kind} model row among {aliases}"); continue
        if r[1] == 0: st["models"].append([r[0], r[1]]); cx.execute("update models set enabled=1 where id=?", (r[0],))
        modes = None if kind == "chat" else json.dumps([kind])
        cur = cx.execute("insert into model_grants(model_id,subject_type,subject_id,effect,modes) values(?,?,?,?,?)", (r[0], "user", uid, "allow", modes)); st["grant_rows"].append(cur.lastrowid)
        print(f"granted to the test user only: {kind} -> {r[2]}")
    cx.commit(); cx.close(); json.dump(st, open(STATE, "w"))
    ui, media, chat = me_after_login()
    print("modes:", {k: v.get("enabled") for k, v in ui["modes"].items()}); print("operations:", {k: (v.get("enabled") if isinstance(v, dict) else v) for k, v in ui["operations"].items()})
    print("image models:", media["image"]); print("video models:", media["video"]); print("chat models:", chat[:8])
elif CMD == "cleanup":
    st = json.load(open(STATE)); cx = sqlite3.connect(f"{DATA}/semechka.db", timeout=30); cx.execute("pragma busy_timeout=30000")
    for rid in st["grant_rows"]: cx.execute("delete from model_grants where id=?", (rid,))
    for mid, was in st["models"]: cx.execute("update models set enabled=? where id=?", (was, mid))
    cx.commit(); cx.close()
    r = subprocess.run([PY, "-I", f"{H}/semechka-scripts/accept_accounts.py", "delete", "--data", DATA, "--creds", CRED], capture_output=True, text=True)
    print(r.stdout.strip().replace(EMAIL, "<test-user>").replace("release-acceptance-admin@accept.invalid", "<test-admin>")); print(r.stderr.strip()[-300:])
    after = fp(); same = {k: st["before"][k] == after[k] for k in st["before"]}
    print("PASS" if all(same.values()) else "FAIL", "production data identical to before:", {k: v for k, v in same.items() if not v} or "all fingerprints equal")
