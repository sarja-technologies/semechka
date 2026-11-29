"""The workspace file helper protocol (fsd.py) as the service drives it (fsclient.py); here it runs without a user
namespace (tests), in production under `podman unshare`."""
import asyncio
import os

import pytest

from semechka_workhost.fsclient import FsHelper, RemoteWorkspace
from semechka_workhost.paths import PathError


def _run(coro):
    return asyncio.run(coro)


def test_helper_round_trip_and_root_checks(cfg, tmp_path):
    from semechka_workhost.config import ensure_dirs
    ensure_dirs(cfg)
    logs = []

    async def go():
        fs = FsHelper(cfg, lambda ev, **kw: logs.append(ev))
        try:
            r, _ = await fs.call("ping")
            assert r["pong"] and r["owner"] is None            # not root here: owners are left alone
            r, _ = await fs.call("mkws", "", {"instance": "inst", "ws": "w1"})
            w = RemoteWorkspace(fs, r["path"])
            data = bytes(range(256)) * 4096                    # 1 MiB of binary, all byte values
            assert (await w.write("d/x.bin", data))["size"] == len(data)
            got, size, trunc = await w.read("d/x.bin", 10 ** 7)
            assert got == data and size == len(data) and not trunc
            assert (await w.tree("", 3))[0][1]["path"] == "d/x.bin"
            assert await w.usage_bytes() >= len(data)
            with pytest.raises(PathError) as e:
                await w.read("../../x", 10)
            assert e.value.status == 400
            for bad_root in ("/etc", str(tmp_path), str(cfg.ws_root / "inst"), str(cfg.ws_root / "inst" / "w1" / "d")):
                with pytest.raises(PathError):
                    await RemoteWorkspace(fs, bad_root).tree("")
            with pytest.raises(PathError):
                await fs.call("no-such-op", r["path"])
            r2, _ = await fs.call("sockdir")
            assert oct(os.stat(r2["path"]).st_mode & 0o777) == "0o711"
            # a dead helper is restarted and a safe (read-only) request is retried
            fs._proc.kill()
            await fs._proc.wait()
            assert (await w.tree(""))[0][0]["path"] == "d"
            assert "fs_helper_restart" in logs
            await w.remove_all()
            assert not (cfg.ws_root / "inst" / "w1").exists()
        finally:
            await fs.close()
    _run(go())
