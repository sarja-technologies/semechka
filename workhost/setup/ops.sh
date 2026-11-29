#!/usr/bin/env bash
# Day-to-day operations of the workhost, run as root (they act as workrun where needed). Read-only unless stated.
#   ops.sh status                 unit state, transient exec units, containers, pods, slice limits, egress counters, ufw rule
#   ops.sh logs [N]               last N lines of the API's journal (structured JSON; no secrets, no file contents)
#   ops.sh start|stop|restart     manage semechka-workhost.service (changes state)
#   ops.sh build-status           tail of the newest image build log and its exit code
#   ops.sh stop-build <unit>      stop a running image build (changes state)
#   ops.sh ps <container>         processes inside one Semechka container (to verify a cancel)
#   ops.sh images                 installed images
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
require_root
UID_W=$(account_uid)
cmd="${1:-status}"
case "$cmd" in
  status)
    say "semechka-workhost.service"
    as_account systemctl --user --no-pager status semechka-workhost.service 2>&1 | head -12 || true
    say "exec supervisor units"
    as_account systemctl --user --no-pager list-units --all 'swx-*' 'swk-build-*' 2>&1 | head -30 || true
    say "containers"
    as_account podman ps -a --filter label=semechka.work=1 --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}' || true
    as_account podman pod ps || true
    say "slice user-$UID_W.slice"
    systemctl show "user-$UID_W.slice" -p MemoryCurrent -p MemoryMax -p MemoryHigh -p MemorySwapMax -p CPUQuotaPerSecUSec -p TasksMax -p TasksCurrent
    say "egress table"
    systemctl is-active semechka-work-egress.service || true
    nft list chain inet semechka_work from_workrun 2>/dev/null | grep -E 'counter|accept' || echo "table not loaded"
    say "ufw"
    ufw status numbered | grep -E "$PORT" || echo "no ufw rule for $PORT"
    say "data disk"
    df -h /mnt/storage | tail -1
    ;;
  logs)
    n="${2:-100}"; [[ "$n" =~ ^[0-9]+$ ]] || n=100
    as_account journalctl --user -u semechka-workhost.service -n "$n" --no-pager -o cat 2>&1 || \
      journalctl _UID="$UID_W" -n "$n" --no-pager -o cat
    ;;
  start|stop|restart)
    as_account systemctl --user "$cmd" semechka-workhost.service
    sleep 2
    as_account systemctl --user --no-pager status semechka-workhost.service 2>&1 | head -6 || true
    ;;
  build-status)
    log=$(ls -1t "$ROOT"/logs/build-*.log 2>/dev/null | head -1 || true)
    [ -n "$log" ] || { echo "no build log"; exit 0; }
    echo "log: $log ($(stat -c %s "$log") bytes)"
    if [ -f "$log.exit" ]; then echo "EXIT=$(cat "$log.exit")"; else echo "STILL RUNNING (no exit file)"; fi
    grep -E '^== ' "$log" | tail -12 || true
    echo "-- last lines --"
    tail -n "${2:-15}" "$log"
    ;;
  stop-build)
    u="${2:-}"; [[ "$u" =~ ^swk-build-[0-9]{8}-[0-9]{6}$ ]] || { echo "usage: ops.sh stop-build swk-build-YYYYMMDD-HHMMSS" >&2; exit 2; }
    as_account systemctl --user stop "$u.service" && echo "stopped $u"
    ;;
  ps)
    c="${2:-}"; [[ "$c" =~ ^swk-[A-Za-z0-9-]+$ ]] || { echo "usage: ops.sh ps swk-<session>" >&2; exit 2; }
    as_account podman exec "$c" ps -eo pid,user,etime,args
    ;;
  images)
    as_account podman images --format 'table {{.Repository}}:{{.Tag}}\t{{.ID}}\t{{.Digest}}\t{{.Size}}'
    ;;
  image-config)
    ref="${2:-}"; [[ "$ref" =~ ^[a-z0-9./:@_-]+$ ]] || { echo "usage: ops.sh image-config <image>" >&2; exit 2; }
    as_account podman image inspect --format 'user={{.Config.User}} entrypoint={{.Config.Entrypoint}} cmd={{.Config.Cmd}} workdir={{.Config.WorkingDir}} volumes={{.Config.Volumes}} ports={{.Config.ExposedPorts}}' "$ref"
    as_account podman image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$ref" | sed -E 's/^([A-Za-z_]*(SECRET|KEY|TOKEN|PASS)[A-Za-z_]*)=.*/\1=<hidden>/'
    ;;
  *) echo "unknown command $cmd" >&2; exit 2 ;;
esac
