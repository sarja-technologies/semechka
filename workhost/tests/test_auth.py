"""Request signing (API.md section 1): canonical string, skew, replay, unknown key, wrong body, allowlist."""
import os
import secrets
import time

import pytest

from semechka_workhost import auth


def test_canonical_string_and_known_vector():
    key = bytes(range(32))
    c = auth.canonical("get", "/v1/capacity", "", "1700000000", "n" * 16, b"")
    assert c == b"GET\n/v1/capacity\n\n1700000000\nnnnnnnnnnnnnnnnn\ne3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    # fixed vector so the Semechka client (written separately) can check itself against the same value
    assert auth.sign(key, "GET", "/v1/capacity", "", "1700000000", "n" * 16, b"") == \
        __import__("hmac").new(key, c, "sha256").hexdigest()
    assert auth.key_id(key) == "k-" + __import__("hashlib").sha256(key).hexdigest()[:12]


def _headers(key, method, path, query, body, ts=None, nonce=None):
    t = str(int(ts if ts is not None else time.time()))
    n = nonce or secrets.token_hex(12)
    return {"x-wh-key": auth.key_id(key), "x-wh-ts": t, "x-wh-nonce": n, "x-wh-sig": auth.sign(key, method, path, query, t, n, body)}


def test_verifier_accepts_good_and_rejects_every_kind_of_bad():
    key = secrets.token_bytes(32)
    v = auth.Verifier({auth.key_id(key): key}, 120, started_at=time.time() - 1000)
    h = _headers(key, "POST", "/v1/sessions", "", b'{"a":1}')
    assert v.verify("POST", "/v1/sessions", "", h, b'{"a":1}') == auth.key_id(key)
    with pytest.raises(auth.AuthError) as e:                 # same nonce again
        v.verify("POST", "/v1/sessions", "", h, b'{"a":1}')
    assert e.value.code == "replayed_request"
    for mutate, code in [
        (lambda h: {**h, "x-wh-sig": "0" * 64}, "bad_signature"),
        (lambda h: {**h, "x-wh-key": "k-000000000000"}, "unknown_key"),
        (lambda h: {k: x for k, x in h.items() if k != "x-wh-sig"}, "unauthorized"),
    ]:
        with pytest.raises(auth.AuthError) as e:
            v.verify("POST", "/v1/sessions", "", mutate(_headers(key, "POST", "/v1/sessions", "", b"{}")), b"{}")
        assert e.value.code == code
    # body, path, query and method are all covered by the signature
    h = _headers(key, "POST", "/v1/sessions", "", b"{}")
    for args in [("POST", "/v1/sessions", "", b"{ }"), ("POST", "/v1/sessionsX", "", b"{}"), ("POST", "/v1/sessions", "a=1", b"{}"),
                 ("PUT", "/v1/sessions", "", b"{}")]:
        with pytest.raises(auth.AuthError) as e:
            v.verify(args[0], args[1], args[2], dict(h), args[3])
        assert e.value.code == "bad_signature"
    for skew in (-121, 121):
        with pytest.raises(auth.AuthError) as e:
            v.verify("GET", "/v1/capacity", "", _headers(key, "GET", "/v1/capacity", "", b"", ts=time.time() + skew), b"")
        assert e.value.code == "stale_request"


def test_requests_signed_before_the_service_started_are_refused():
    key = secrets.token_bytes(32)
    v = auth.Verifier({auth.key_id(key): key}, 120, started_at=time.time())
    with pytest.raises(auth.AuthError) as e:
        v.verify("GET", "/v1/capacity", "", _headers(key, "GET", "/v1/capacity", "", b"", ts=time.time() - 60), b"")
    assert e.value.code == "stale_request"


def test_nonce_cache_is_bounded():
    c = auth.NonceCache(240, max_entries=100)
    now = time.time()
    for i in range(500):
        assert c.check_and_add(f"nonce-{i:010d}", now)
    assert len(c._seen) <= 100


def test_key_files_must_be_private(tmp_path):
    p = tmp_path / "k"
    p.write_text(secrets.token_hex(32))
    os.chmod(p, 0o644)
    with pytest.raises(ValueError):
        auth.read_key_file(str(p))
    os.chmod(p, 0o600)
    assert len(auth.read_key_file(str(p))) == 32
    assert auth.load_keys([str(p), str(tmp_path / "missing-probe.key")])
    with pytest.raises(ValueError):
        auth.load_keys([str(tmp_path / "missing")])


def test_api_rejects_unsigned_and_bad_requests_but_health_is_open(api, key):
    assert api.get("/health", sign=False).json() == {"ok": True}
    r = api.get("/v1/capacity", sign=False)
    assert r.status_code == 401 and r.json()["detail"]["code"] == "unauthorized"
    r = api.get("/v1/does-not-exist", sign=False)
    assert r.status_code == 401                                 # auth before routing: no route discovery
    assert api.get("/v1/capacity").status_code == 200
    r = api.get("/v1/capacity", key=secrets.token_bytes(32))
    assert r.json()["detail"]["code"] == "unknown_key"
    r = api.request("GET", "/v1/capacity", nonce="fixed-nonce-0123456789")
    assert r.status_code == 200
    r = api.request("GET", "/v1/capacity", nonce="fixed-nonce-0123456789")
    assert r.json()["detail"]["code"] == "replayed_request"
    r = api.get("/v1/capacity", ts=time.time() - 600)
    assert r.json()["detail"]["code"] == "stale_request"
    assert any(ev == "auth_rejected" for ev, _ in api.logs)
    assert not any("sig" in str(kw).lower() and len(str(kw)) > 64 for _, kw in api.logs)


def test_source_allowlist_is_checked_first(cfg, key):
    from fastapi.testclient import TestClient

    from semechka_workhost.app import create_app
    cfg.allowed_clients = ["192.0.2.10"]
    app = create_app(cfg, keys={auth.key_id(key): key}, log=lambda *a, **k: None)
    with TestClient(app) as c:
        r = c.get("/health")
        assert r.status_code == 403 and r.json()["detail"]["code"] == "forbidden_client"
