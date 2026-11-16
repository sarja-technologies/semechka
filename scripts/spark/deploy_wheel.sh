#!/usr/bin/env bash
# Update ONE Semechka instance on the Spark from a wheel (run ON the Spark). Refuses while a media job is active; takes a recovery point first; schema is unchanged,
# so rolling back is reinstalling the previous wheel. After the restart the media catalogue rows are refreshed from the engine (new sizes, new profile inputs).
#   deploy_wheel.sh <roasted|salted|staging> <wheel file name in ~/semechka-deploy/releases (or recon3d/...)>
set -euo pipefail
N=${1:?instance}; W=~/semechka-deploy/releases/${2:?wheel}; D=~/semechka-deploy/$N; IP=192.168.20.193
PORT=8787; [ "$N" = salted ] && PORT=8788; [ "$N" = staging ] && PORT=8790
[ -f "$W" ] || { echo "no such wheel $W"; exit 2; }
ACT=$(sqlite3 -readonly "$D/data/semechka.db" "select count(*) from media_jobs where status in ('queued','running')")
[ "$ACT" = 0 ] || { echo "REFUSED: $ACT media job(s) active in $N"; exit 3; }
bash ~/semechka-scripts/backup_instance.sh "$N" 0.13.0-final | head -2
OLD=$("$D/app/venv/bin/python" -m pip show semechka 2>/dev/null | awk '/^Version/{print $2}'); echo "old version: $OLD"
"$D/app/venv/bin/python" -m pip install -q --force-reinstall --no-deps "$W" 2>&1 | tail -2
systemctl --user restart "semechka-$N.service"
for _ in $(seq 1 60); do curl -fsS "http://$IP:$PORT/api/health" >/dev/null 2>&1 && break; sleep 0.5; done
echo "health: $(curl -fsS "http://$IP:$PORT/api/health")"
echo "new version: $("$D/app/venv/bin/python" -m pip show semechka | awk '/^Version/{print $2}')"
cd ~/semechka-scripts && "$D/app/venv/bin/python" migrate_media_to_engine.py "$D/data" --token-file ~/opensfield/config/semechka-media.token --apply 2>&1 | grep -E "REFRESH|invariants|rollback file|backup:" | head -12
echo "rollback: $D/app/venv/bin/python -m pip install --force-reinstall --no-deps <the previous wheel: $OLD, e.g. in ~/semechka-deploy/releases/recon3d or $D/app/releases> ; systemctl --user restart semechka-$N.service"
