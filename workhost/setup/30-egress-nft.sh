#!/usr/bin/env bash
# 30 - Egress policy for the account workrun: its own nft table `inet semechka_work`, loaded at boot by a small unit.
# Rootless containers reach the network only through pasta/slirp4netns, i.e. through ordinary sockets owned by workrun on
# the host, so a rule on the socket owner covers every container of every kind (and the workhost process itself):
#   NEW connections from uid workrun to 0/8 10/8 100.64/10 127/8 169.254/16 172.16/12 192.168/16 (LAN, Spark, libvirt
#   bridges, metadata), reserved/multicast ranges, ::/127 ::ffff:0:0/96 64:ff9b::/96 fc00::/7 fe80::/10 ff00::/8 are refused
#   (TCP with a reset so callers fail fast; anything else dropped, which a UDP sender sees at once as EPERM, the signal
#   the workhost's self-test looks for). The only exception is the local DNS stub 127.0.0.53:53. Replies to connections
#   made TO the account (the API on :8871) are untouched (ct established).
# It is a separate table: ufw's and libvirt's rules are not edited. Idempotent. Undo: 99-uninstall.sh.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
require_root
id "$ACCOUNT" >/dev/null
UID_W=$(account_uid)
# the rule matches a numeric socket owner: make sure it is really the service account (never root, never a person)
if [ "$UID_W" -lt 1000 ] || [ "$(id -un "$UID_W")" != "$ACCOUNT" ] || [ -n "$(id -nG "$ACCOUNT" | tr ' ' '\n' | grep -vx "$ACCOUNT")" ]; then
  echo "refusing: $ACCOUNT (uid $UID_W) is not the locked service account" >&2; exit 1
fi
install -d -m 0755 "$ETC"
cat > "$ETC/egress.nft" <<EOF
#!/usr/sbin/nft -f
# Semechka Work egress policy for account $ACCOUNT (workhost/setup/30-egress-nft.sh). Loaded by semechka-work-egress.service.
table inet semechka_work
delete table inet semechka_work
table inet semechka_work {
  set blocked4 {
    type ipv4_addr; flags interval;
    elements = { 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.0.0.0/24,
                 192.0.2.0/24, 192.168.0.0/16, 198.18.0.0/15, 198.51.100.0/24, 203.0.113.0/24, 224.0.0.0/4, 240.0.0.0/4 }
  }
  set blocked6 {
    type ipv6_addr; flags interval;
    elements = { ::/127, ::ffff:0:0/96, 64:ff9b::/96, 100::/64, 2001:db8::/32, fc00::/7, fe80::/10, ff00::/8 }
  }
  chain output {
    type filter hook output priority filter; policy accept;
    ct state established,related accept
    meta skuid $UID_W jump from_workrun
  }
  chain from_workrun {
    ip daddr 127.0.0.53 udp dport 53 accept
    ip daddr 127.0.0.53 tcp dport 53 accept
    meta l4proto tcp ip daddr @blocked4 counter reject with tcp reset
    meta l4proto tcp ip6 daddr @blocked6 counter reject with tcp reset
    ip daddr @blocked4 counter drop
    ip6 daddr @blocked6 counter drop
  }
}
EOF
chmod 0644 "$ETC/egress.nft"
nft -c -f "$ETC/egress.nft"   # syntax check before anything is loaded

cat > /etc/systemd/system/semechka-work-egress.service <<EOF
[Unit]
Description=Semechka Work egress policy (nft table inet semechka_work for account $ACCOUNT)
Documentation=file://$ETC/egress.nft
DefaultDependencies=no
After=local-fs.target
Before=network-pre.target user@$UID_W.service
Wants=network-pre.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f $ETC/egress.nft
ExecStop=/usr/sbin/nft delete table inet semechka_work

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable semechka-work-egress.service >/dev/null 2>&1
systemctl restart semechka-work-egress.service
say "unit"
systemctl --no-pager status semechka-work-egress.service | head -6
say "table"
nft list table inet semechka_work
