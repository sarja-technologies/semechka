"""The in-process write gate (db.Database.upgrade): a waiter on an event-loop thread gives up quickly, a worker thread waits."""
from __future__ import annotations

import asyncio
import threading
import time

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from semechka.db import Database


@pytest.fixture()
def db(tmp_path):
    d = Database(f"sqlite:///{tmp_path / 'gate.db'}")
    with d.engine.begin() as c:
        c.exec_driver_sql("CREATE TABLE t (x INTEGER)")
    d.loop_wait_s = 0.3
    return d


def test_a_loop_thread_waiter_gives_up_fast_and_the_holder_still_commits(db):
    """The deadlock of 0.21.0: a request's writer holds the gate and needs the loop; a pump waits for the gate ON the loop."""
    held, release = threading.Event(), threading.Event()

    def holder():
        with db.session(write=True) as s:
            s.execute(text("INSERT INTO t VALUES (1)"))
            held.set()
            release.wait(5)

    th = threading.Thread(target=holder)
    th.start()
    assert held.wait(5)

    async def pump_tick():
        t0 = time.monotonic()
        with pytest.raises(OperationalError, match="event loop"):
            with db.session(write=True):
                pass
        return time.monotonic() - t0
    waited = asyncio.run(pump_tick())
    assert waited < 2.0
    release.set()
    th.join(5)
    with db.session(write=True) as s:      # the gate is free again and the holder's row is there
        assert s.execute(text("SELECT count(*) FROM t")).scalar_one() == 1


def test_a_worker_thread_waits_its_turn(db):
    held, release = threading.Event(), threading.Event()

    def holder():
        with db.session(write=True) as s:
            s.execute(text("INSERT INTO t VALUES (1)"))
            held.set()
            release.wait(5)

    th = threading.Thread(target=holder)
    th.start()
    assert held.wait(5)
    threading.Timer(0.8, release.set).start()     # longer than loop_wait_s: a worker thread must not give up

    async def via_thread():
        def write():
            with db.session(write=True) as s:
                s.execute(text("INSERT INTO t VALUES (2)"))
        await asyncio.to_thread(write)
    asyncio.run(via_thread())
    th.join(5)
    with db.session() as s:
        assert s.execute(text("SELECT count(*) FROM t")).scalar_one() == 2
