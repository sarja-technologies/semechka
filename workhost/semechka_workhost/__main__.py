"""Entry points.

  python -m semechka_workhost serve --config <file>   the API (systemd user unit semechka-workhost.service)
  python -m semechka_workhost xsup <exec_dir>         one exec supervisor (started by the API in unit swx-<exec_id>)
  python -m semechka_workhost keyid <key file>        print the key id of an HMAC key file (the id is not secret)
  python -m semechka_workhost egress-check            run the host egress-policy self-test as this account
"""
from __future__ import annotations

import argparse
import sys


def _serve(config: str) -> int:
    import uvicorn

    from .app import create_app, make_logger
    from .config import load

    cfg = load(config)
    log = make_logger(cfg.log_level)
    app = create_app(cfg, log=log)
    svc = app.state.svc

    class Server(uvicorn.Server):
        def handle_exit(self, sig, frame):  # end open SSE streams at once so SIGTERM finishes within seconds
            svc.shutting_down.set()
            super().handle_exit(sig, frame)

    ucfg = uvicorn.Config(app, host=cfg.listen_host, port=cfg.port, ssl_certfile=cfg.tls_cert, ssl_keyfile=cfg.tls_key,
                          access_log=False, log_level="warning", timeout_graceful_shutdown=3, server_header=False,
                          date_header=False, proxy_headers=False, lifespan="on", timeout_keep_alive=30)
    Server(ucfg).run()
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="semechka_workhost")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("serve")
    p.add_argument("--config", required=True)
    p = sub.add_parser("xsup")
    p.add_argument("exec_dir")
    p = sub.add_parser("keyid")
    p.add_argument("key_file")
    p = sub.add_parser("egress-check")
    p.add_argument("--config", default=None)
    a = ap.parse_args(argv)
    if a.cmd == "serve":
        return _serve(a.config)
    if a.cmd == "xsup":
        from .xsup import main as xmain
        return xmain(a.exec_dir)
    if a.cmd == "keyid":
        from .auth import key_id, read_key_file
        print(key_id(read_key_file(a.key_file)))
        return 0
    if a.cmd == "egress-check":
        from .config import load
        from .netcheck import egress_policy_active
        ok, detail = egress_policy_active(load(a.config))
        print(("active" if ok else "NOT ACTIVE") + f": {detail}")
        return 0 if ok else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
