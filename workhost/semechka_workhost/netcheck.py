"""Is the host egress policy (nft table inet semechka_work) really active for this account?

The service cannot read nft rules (no CAP_NET_ADMIN), so it tests their effect: the table drops non-TCP packets from
uid workrun to private/loopback ranges, which makes a UDP send fail at once with EPERM. Without the table the same send
succeeds. The DNS stub must stay reachable. Nothing networked is started unless this test passes, and the reaper stops
networked containers if it ever fails later.
"""
from __future__ import annotations

import errno
import socket

from .config import Config


def _udp_send(target: str) -> int:
    host, _, port = target.rpartition(":")
    fam = socket.AF_INET6 if ":" in host else socket.AF_INET
    s = socket.socket(fam, socket.SOCK_DGRAM)
    try:
        s.settimeout(1)
        s.sendto(b"semechka-workhost egress self-test", (host.strip("[]"), int(port)))
        return 0
    except OSError as e:
        return e.errno or -1
    finally:
        s.close()


def egress_policy_active(cfg: Config) -> tuple[bool, str]:
    for t in cfg.egress_selftest_blocked:
        rc = _udp_send(t)
        if rc != errno.EPERM:
            return False, f"a datagram to {t} was not refused by the host policy"
    rc = _udp_send(cfg.egress_selftest_allowed)
    if rc != 0:
        return False, f"the DNS stub {cfg.egress_selftest_allowed} is not reachable ({errno.errorcode.get(rc, rc)})"
    return True, "active"
