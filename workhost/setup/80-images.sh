#!/usr/bin/env bash
# 80 - Build the images as workrun, detached: a transient user unit `swk-build-<time>` (Nice=10, idle I/O, at most 2 h)
# runs app/src/images/build.sh and writes the log plus an exit-code file to /mnt/storage/semechka-work/logs/.
# Returns at once and prints the log path; follow it with `ops.sh build-status`.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
require_root
[ -f "$ROOT/app/src/images/build.sh" ] || { echo "run 70-deploy.sh first (it copies the image sources)" >&2; exit 1; }
ts=$(date +%Y%m%d-%H%M%S)
LOG="$ROOT/logs/build-$ts.log"
as_account systemd-run --user --quiet --collect --unit "swk-build-$ts" -p Nice=10 -p IOSchedulingClass=idle \
  -p RuntimeMaxSec=7200 -p StandardOutput="append:$LOG" -p StandardError="append:$LOG" \
  -- bash -c "bash '$ROOT/app/src/images/build.sh'; echo \$? > '$LOG.exit'"
echo "started swk-build-$ts, log $LOG"
