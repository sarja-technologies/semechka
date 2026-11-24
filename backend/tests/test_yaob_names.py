"""Official Yaob product ids (2026-11-24): migration 13 moves stored Yaob rows and history to the official ids, keeps
every conversation openable, removes the retired original N10K, and downgrades to the exact previous state.

Counts and values are checked before the upgrade, after it, after a repeated upgrade, and after the downgrade."""
import json

from sqlalchemy import func, select, text

from semechka import migrations, services
from semechka.adapters import yaob
from semechka.models import Backend, Conversation, Message, Model, ModelGrant, SettingValue, User


def _counts(s):
    return {
        "backends": s.scalar(select(func.count()).select_from(Backend)),
        "models": s.scalar(select(func.count()).select_from(Model)),
        "conversations": s.scalar(select(func.count()).select_from(Conversation)),
        "messages": s.scalar(select(func.count()).select_from(Message)),
        "grants": s.scalar(select(func.count()).select_from(ModelGrant)),
    }


def _seed(st):
    """A database as release 0.20.0 left it: three Yaob backends (N10K-C4B, N119M-C4B, retired N10K) with history."""
    with st.db.session(write=True) as s:
        uid = s.execute(select(User.id)).scalars().first()
        ba = Backend(name="Yaob N10K-C4B", adapter="yaob", base_url="http://127.0.0.1:8842/v1", enabled=True,
                     options={"primary_model": "yaob-c4b-n10k", "systemd_unit": "yaob-next.service",
                              "peer_yaob_urls": ["http://127.0.0.1:8843", "http://127.0.0.1:8841"]})
        bb = Backend(name="Yaob Origin N119M", adapter="yaob", base_url="http://127.0.0.1:8843/v1", enabled=True,
                     options={"primary_model": "yaob-c4b-mpn14b", "peer_yaob_urls": ["http://127.0.0.1:8842"]})
        bc = Backend(name="Yaob N10K", adapter="yaob", base_url="http://127.0.0.1:8841/v1", enabled=True,
                     options={"primary_model": "yaob-n10k", "peer_yaob_urls": ["http://127.0.0.1:8843"]})
        s.add_all([ba, bb, bc])
        s.flush()
        ma = Model(backend_id=ba.id, real_id="yaob-c4b-n10k", alias="Yaob Next (N10K-C4B)", enabled=True,
                   meta={"yaob": True, "display_name": "Yaob Next (N10K-C4B)", "canonical_id": "yaob-c4b-n10k"})
        mb = Model(backend_id=bb.id, real_id="yaob-c4b-mpn14b", alias="Yaob Origin N119M", enabled=True,
                   meta={"yaob": True, "legacy_ids": ["yaob-origin"], "canonical_id": "yaob-origin"})
        mc = Model(backend_id=bc.id, real_id="yaob-n10k", alias="Yaob N10K", enabled=True, meta={"yaob": True})
        s.add_all([ma, mb, mc])
        s.flush()
        s.add(ModelGrant(model_id=mc.id, subject_type="role", subject_id="owner", effect="allow"))
        c1 = Conversation(user_id=uid, model_id=ma.id, title_enc=b"x")
        c2 = Conversation(user_id=uid, model_id=mc.id, title_enc=b"x")
        c3 = Conversation(user_id=uid, model_id=mb.id, title_enc=b"x")
        s.add_all([c1, c2, c3])
        s.flush()
        m1 = Message(conversation_id=c1.id, role="assistant", model_id=ma.id, content_enc=b"x",
                     stats={"model_real_id": "yaob-c4b-n10k", "runtime": "yaob"})
        m2 = Message(conversation_id=c2.id, role="assistant", model_id=mc.id, content_enc=b"x",
                     stats={"model_real_id": "yaob-n10k", "runtime": "yaob"})
        m3 = Message(conversation_id=c3.id, role="assistant", model_id=mb.id, content_enc=b"x",
                     stats={"model_real_id": "yaob-c4b-mpn14b", "runtime": "yaob"})
        s.add_all([m1, m2, m3])
        s.flush()
        s.add(SettingValue(key="models.default.chat", scope_type="deployment", scope_id="", value={"v": mc.id}))
        user = s.get(User, uid)
        user.prefs = {**(user.prefs or {}), "favourite_models": [mc.id, mb.id]}
        ids = {"a": ma.id, "b": mb.id, "c": mc.id, "ba": ba.id, "bb": bb.id, "bc": bc.id,
               "c1": c1.id, "c2": c2.id, "c3": c3.id, "m1": m1.id, "m2": m2.id, "m3": m3.id}
    with st.db.engine.begin() as conn:
        conn.execute(text("update meta set value='12' where key='schema_version'"))
    return ids


def _state(st):
    with st.db.session() as s:
        models = {m.id: (m.backend_id, m.real_id, m.alias, m.enabled, m.hidden, m.available)
                  for m in s.execute(select(Model)).scalars()}
        convs = {c.id: c.model_id for c in s.execute(select(Conversation)).scalars()}
        msgs = {m.id: (m.model_id, (m.stats or {}).get("model_real_id")) for m in s.execute(select(Message)).scalars()}
        backends = {b.id: (b.name, b.options) for b in s.execute(select(Backend)).scalars()}
        prefs = s.get(User, s.execute(select(User.id)).scalars().first()).prefs
        default = s.execute(text("select value from setting_values where key='models.default.chat'")).scalar()
        counts = _counts(s)
    return {"models": models, "convs": convs, "msgs": msgs, "backends": backends, "prefs": prefs,
            "default": default, "counts": counts}


def test_upgrade_moves_history_to_official_ids_and_downgrade_restores_exactly(owner, st):
    ids = _seed(st)
    before = _state(st)
    assert before["counts"]["conversations"] == 3 and before["counts"]["messages"] == 3  # the owner fixture adds none

    ran = migrations.apply(st.db)
    assert any(r.startswith("13:") for r in ran)
    after = _state(st)

    # the retired N10K backend and its row are gone; its grant went with it; nothing else was deleted
    assert ids["bc"] not in after["backends"] and ids["c"] not in after["models"]
    assert after["counts"]["backends"] == before["counts"]["backends"] - 1  # the retired N10K backend
    assert after["counts"]["models"] == before["counts"]["models"] - 1
    assert after["counts"]["grants"] == before["counts"]["grants"] - 1  # the grant on the retired row went with it
    assert after["counts"]["conversations"] == before["counts"]["conversations"] == 3
    assert after["counts"]["messages"] == before["counts"]["messages"] == 3
    # the official rows keep their primary keys (history points at them) and carry the official ids and names
    assert after["models"][ids["a"]][1:3] == ("yaob-n10k-c4b", "Yaob N10K-C4B")
    assert after["models"][ids["b"]][1:3] == ("yaob-n119m-c4b", "Yaob N119M-C4B")
    # conversations: the retired N10K history continues on the successor, the others keep their model
    assert after["convs"][ids["c1"]] == ids["a"] and after["convs"][ids["c2"]] == ids["a"]
    assert after["convs"][ids["c3"]] == ids["b"]
    # messages keep their model link, and their statistics name the official id
    assert after["msgs"][ids["m2"]] == (ids["a"], "yaob-n10k-c4b")
    assert after["msgs"][ids["m1"]] == (ids["a"], "yaob-n10k-c4b")
    assert after["msgs"][ids["m3"]] == (ids["b"], "yaob-n119m-c4b")
    # settings and favourites follow the successor
    assert json.loads(after["default"])["v"] == ids["a"]
    assert after["prefs"]["favourite_models"] == [ids["a"], ids["b"]]
    # backend options: official primary models; the retired URL is no longer a peer
    opts_a = after["backends"][ids["ba"]][1]
    assert opts_a["primary_model"] == "yaob-n10k-c4b" and opts_a["peer_yaob_urls"] == ["http://127.0.0.1:8843"]
    assert after["backends"][ids["bb"]][1]["primary_model"] == "yaob-n119m-c4b"
    assert after["backends"][ids["bb"]][1]["peer_yaob_urls"] == ["http://127.0.0.1:8842"]

    # the old ids still resolve for API clients and bookmarks, and the retired one resolves to its successor
    with st.db.session() as s:
        assert services.resolve_model(s, "yaob-c4b-n10k").id == ids["a"]
        assert services.resolve_model(s, "yaob-origin").id == ids["b"]
        assert services.resolve_model(s, "yaob-n10k").id == ids["a"]
        assert services.resolve_model(s, "yaob-n10k-c4b").id == ids["a"]

    # running the upgrade step again on the upgraded data changes nothing (idempotent) ...
    with st.db.engine.begin() as conn:
        migrations.MIGRATIONS[13].up(conn, migrations.Ctx())
    assert _state(st) == after
    # ... and a rollback followed by a new upgrade reproduces the same result
    migrations.downgrade(st.db, 12)
    migrations.apply(st.db)
    assert _state(st) == after

    # downgrade restores the exact previous state (rows, history, statistics, settings, favourites, options)
    migrations.downgrade(st.db, 12)
    restored = _state(st)
    assert restored["models"] == before["models"]
    assert restored["convs"] == before["convs"]
    assert restored["msgs"] == before["msgs"]
    assert restored["backends"] == before["backends"]
    assert restored["prefs"] == before["prefs"]
    assert restored["default"] == before["default"]
    assert restored["counts"] == before["counts"]
    with st.db.engine.connect() as c:
        assert migrations.current_version(c) == 12
        assert c.execute(text("select count(*) from setting_values where key='yaob.migration13'")).scalar() == 0


def test_a_database_without_yaob_is_untouched_by_the_upgrade(owner, st):
    with st.db.engine.begin() as conn:
        conn.execute(text("update meta set value='12' where key='schema_version'"))
    before = _state(st)
    migrations.apply(st.db)
    assert _state(st)["models"] == before["models"]
    with st.db.engine.connect() as c:
        assert c.execute(text("select count(*) from setting_values where key='yaob.migration13'")).scalar() == 0


def test_legacy_ids_map_exactly_and_the_retired_id_is_never_a_product():
    assert yaob.official_id("yaob-n10k") is None  # the retired N10K is not a product, and not a prefix match
    assert yaob.official_id("yaob-n10k-c4b") == "yaob-n10k-c4b"
    assert yaob.official_id("yaob-c4b-mpn14b") == "yaob-n119m-c4b"
    assert yaob.official_id("yaob-origin-core") is None
    assert set(yaob.OFFICIAL_RELEASES) == {"yaob-n10k-c4b", "yaob-n119m-c4b"}
