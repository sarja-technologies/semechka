"""Relay one browser request (JSON line on stdin) to browserd over /tmp/browserd.sock and print its JSON reply.
Run by the workhost as `podman exec -i <session> python3 -I /opt/semechka/bctl.py`."""
import json
import socket
import sys
import time

SOCK = "/tmp/browserd.sock"


def main():
    req = sys.stdin.readline()
    if not req.endswith("\n"):
        req += "\n"
    deadline = time.time() + 25  # the daemon needs a moment after the session starts
    while True:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.connect(SOCK)
            break
        except (FileNotFoundError, ConnectionRefusedError):
            s.close()
            if time.time() > deadline:
                print(json.dumps({"error": {"code": "browser_error", "message": "The browser is not running."}}))
                return
            time.sleep(0.3)
    s.settimeout(85)
    s.sendall(req.encode())
    buf = bytearray()
    try:
        while not buf.endswith(b"\n") and len(buf) < 8 * 1024 * 1024:
            b = s.recv(65536)
            if not b:
                break
            buf += b
    except socket.timeout:
        print(json.dumps({"error": {"code": "timeout", "message": "The browser did not answer in time."}}))
        return
    sys.stdout.write(buf.decode("utf-8", "replace").strip() + "\n")


if __name__ == "__main__":
    main()
