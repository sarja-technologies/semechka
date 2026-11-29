#!/usr/bin/env bash
# Writes a tar stream of ONLY ca.pem and hmac.key to stdout, for piping straight into the Spark over ssh:
#   aurora-sudo <stage>/export-client-secrets.sh | ssh spark 'umask 077; mkdir -p ~/semechka-deploy/secrets/workhost && \
#       tar -x -C ~/semechka-deploy/secrets/workhost --no-same-owner'
# Never run it to a terminal. Nothing else is written to stdout; diagnostics go to stderr.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
require_root
if [ -t 1 ]; then echo "refusing to write key material to a terminal" >&2; exit 1; fi
tar -C "$ROOT/secrets" --owner=0 --group=0 --mode=0600 -cf - ca.pem hmac.key
echo "exported ca.pem and hmac.key" >&2
