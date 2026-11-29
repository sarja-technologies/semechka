#!/usr/bin/env python3
"""Operator-side: Work 0.22.0 deploy acceptance on Salted with the two THROWAWAY accounts made by accept_accounts.py.

    <venv>/bin/python -I work2_salted_accept.py prepare --data ~/semechka-deploy/salted/data \
        --accept-creds ~/semechka-deploy/secrets/salted-work2-accept-credentials.txt \
        --out ~/semechka-deploy/secrets/salted-work2-e2e.json --models gemma-4-26b-a4b
    <venv>/bin/python -I work2_salted_accept.py revert --data ~/semechka-deploy/salted/data \
        --out ~/semechka-deploy/secrets/salted-work2-e2e.json

prepare: gives the two throwaway accounts Work access (mode.work as a per-person override) and the named models as per-PERSON grants
         (subject user, modes ["chat"]: Work uses the chat grant, services.GRANT_MODE); a model that was switched off is switched on, and since nobody else
         has an allow rule for it, nobody else can use it (catalog_svc.decide: no matching allow means no access). Writes the
         e2e credentials file (0600) and remembers what it changed in that file.
revert:  removes exactly those grants and restores each model's previous on/off flag. The accounts themselves are deleted with
         accept_accounts.py delete (which also removes their Work data and queues their workspaces on the execution host).
Passwords are only read from and written to 0600 files, never printed.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys


def write_private(path: pathlib.Path, data: dict) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    os.chmod(path, 0o600)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["prepare", "revert"])
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--accept-creds", default="")
    ap.add_argument("--models", default="gemma-4-26b-a4b")
    a = ap.parse_args()
    data, out = pathlib.Path(a.data).expanduser(), pathlib.Path(a.out).expanduser()
    if "roasted" in data.parts or "staging" in data.parts:
        sys.exit("refusing: this helper is for the Salted acceptance only")

    from sqlalchemy import select

    from semechka import audit
    from semechka.config import Config
    from semechka.models import Model, ModelGrant, User, UserOverride
    from semechka.state import AppState

    cfg = Config(data_dir=data)
    cfg.background = False
    st = AppState.build(cfg)

    if a.cmd == "prepare":
        rows = [ln.split("\t") for ln in pathlib.Path(a.accept_creds).expanduser().read_text().splitlines()
                if ln.strip() and not ln.startswith("#")]
        acc = {e.strip(): p.strip() for e, p in rows}
        user = next(e for e in acc if "-user@" in e)
        admin = next(e for e in acc if "-admin@" in e)
        changed = {"models": {}, "user_ids": []}
        with st.db.session(write=True) as s:
            ids = []
            for email in (user, admin):
                u = s.execute(select(User).where(User.email == email)).scalar_one()
                ids.append(u.id)
                ov = s.get(UserOverride, u.id)
                if ov is None:
                    ov = UserOverride(user_id=u.id, grants=[], denies=[])
                    s.add(ov)
                if "mode.work" not in (ov.grants or []):
                    ov.grants = [*(ov.grants or []), "mode.work"]
                audit.record(s, "operator", "user.override", u.id, {"source": "work2_salted_accept.py", "perm": "mode.work"})
            changed["user_ids"] = ids
            for real_id in [m.strip() for m in a.models.split(",") if m.strip()]:
                m = s.execute(select(Model).where(Model.real_id == real_id)).scalars().first()
                if m is None:
                    sys.exit(f"no model {real_id} on this instance")
                changed["models"][m.id] = {"real_id": real_id, "was_enabled": bool(m.enabled)}
                m.enabled = True
                for uid in ids:
                    if s.execute(select(ModelGrant).where(ModelGrant.model_id == m.id, ModelGrant.subject_type == "user",
                                                          ModelGrant.subject_id == uid)).scalar_one_or_none() is None:
                        s.add(ModelGrant(model_id=m.id, subject_type="user", subject_id=uid, effect="allow", modes=["chat"]))   # Work uses the chat grant (services.GRANT_MODE)
                audit.record(s, "operator", "model.grant", m.id, {"source": "work2_salted_accept.py", "subjects": "2 throwaway accounts",
                                                                   "modes": ["chat"]})
            s.commit()
        write_private(out, {"owner": {"email": user, "password": acc[user]}, "b": {"email": admin, "password": acc[admin]},
                            "changed": changed, "note": "Throwaway Salted acceptance accounts; deleted after the run."})
        print("prepared: Work access for 2 throwaway accounts; models for Work:",
              {v["real_id"]: ("was on" if v["was_enabled"] else "was off, now on for these 2 only") for v in changed["models"].values()})
        print("e2e credentials in", out, "(0600)")
        return 0

    state = json.loads(out.read_text())["changed"]
    with st.db.session(write=True) as s:
        for mid, info in state["models"].items():
            for g in s.execute(select(ModelGrant).where(ModelGrant.model_id == mid, ModelGrant.subject_type == "user",
                                                        ModelGrant.subject_id.in_(state["user_ids"]))).scalars():
                s.delete(g)
            m = s.get(Model, mid)
            if m is not None:
                m.enabled = info["was_enabled"]
            audit.record(s, "operator", "model.grant.revert", mid, {"source": "work2_salted_accept.py"})
        s.commit()
    print("reverted:", {v["real_id"]: ("on" if v["was_enabled"] else "off") for v in state["models"].values()})
    out.unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main())
