#!/usr/bin/env bash
# 40 - One ufw rule: TCP 8871 (the workhost API) from the Spark (192.168.20.193) only. Nothing else in ufw is changed.
# Idempotent (ufw skips an existing rule). Undo: 99-uninstall.sh.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
require_root
if ! ufw status | grep -q "^Status: active"; then echo "ufw is not active; refusing to guess the firewall state" >&2; exit 1; fi
ufw allow proto tcp from "$SPARK_IP" to any port "$PORT" comment 'semechka-workhost'
ufw status numbered | grep -E "$PORT" || true
