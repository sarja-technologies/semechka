"""GET /api/work/v2/status while Work is switched off (0.22.0 integration-web).

The web app asks it on every page load for people who hold `mode.work`. Switched off, it answers {enabled: false} with the
reason instead of a 403 (which the browser logs as a failed request on every page). Without the permission it is still the
gate's 403, and anonymous callers still get 401. Every other /api/work/v2 route keeps the gate's 403.
"""
from __future__ import annotations

from .conftest import Api, make_user
from .work_helpers import setting


def test_status_while_work_is_off(owner, app):
    r = owner.get("/api/work/v2/status")
    assert r.status_code == 200, r.text
    assert r.json() == {"enabled": False, "code": "disabled", "message": "Work is turned off by your administrator."}
    assert owner.get("/api/work/v2/profiles").status_code == 403          # the rest of the API keeps the gate

    setting(owner, "modes.work.enabled", True)
    r = owner.get("/api/work/v2/status")
    assert r.status_code == 200 and r.json()["enabled"] is False
    assert r.json()["message"] == "Semechka Work is not switched on for this server."

    member = make_user(owner, app, "member@example.test", role="member")   # no mode.work
    r = member.get("/api/work/v2/status")
    assert r.status_code == 403, r.text
    assert Api(app).get("/api/work/v2/status").status_code == 401


def test_status_while_work_is_on(owner):
    for k, v in (("modes.work.enabled", True), ("work2.enabled", True)):
        setting(owner, k, v)
    r = owner.get("/api/work/v2/status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["enabled"] is True and "limits" in body and "modes" in body
