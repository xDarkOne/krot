# relocate: переезд узла на новый IP после клонирования у хостера (команды relocate и vpnkit-reip).
# Параметры: VK_NODE, VK_ROLE, VK_DOMAIN, VK_PEER_NAME. Описание — docs/20-server-modules/relocate.md
: "${VK_NODE:?}" "${VK_ROLE:?}" "${VK_DOMAIN:=}" "${VK_PEER_NAME:=}"
for f in relocate vpnkit-reip vpnkit-dns; do [ -s "$VK_RUN/src/$f" ] || die "нет файла $f от пульта"; done
apt_install python3 openssh-client iproute2
put /usr/local/sbin/vpnkit-reip 755 < "$VK_RUN/src/vpnkit-reip"
put /usr/local/sbin/relocate 755 < "$VK_RUN/src/relocate"
put /usr/local/sbin/vpnkit-dns 755 < "$VK_RUN/src/vpnkit-dns"
mkdir -p /etc/vpnkit; chmod 700 /etc/vpnkit
printf 'NODE=%s\nROLE=%s\nDOMAIN=%s\nPEER_NAME=%s\n' "$VK_NODE" "$VK_ROLE" "$VK_DOMAIN" "$VK_PEER_NAME" | put /etc/vpnkit/relocate.conf 600
if [ -n "${VK_CF_DNS_TOKEN:-}" ]; then
  printf 'TOKEN=%s\nZONE=%s\nMANAGED=%s\n' "$VK_CF_DNS_TOKEN" "$VK_DOMAIN" "$VK_CF_DNS_NAMES" | put /etc/vpnkit/cloudflare.conf 600
fi
if [ -n "${VK_PEER_DNS:-}" ]; then
  put /usr/local/sbin/vpnkit-peerfollow 755 < "$VK_RUN/src/vpnkit-peerfollow.py"
  python3 - <<'PY' | put /etc/vpnkit/peerfollow.json 600
import json, os
print(json.dumps({key.lower(): os.environ['VK_' + key] for key in ('ROLE', 'PEER_DNS', 'PEER_IP', 'PEER_TUN')}))
PY
  cat <<'EOF' | put /etc/systemd/system/vpnkit-peerfollow.service 644
[Unit]
Description=Follow the cascade peer after a DNS move
After=network-online.target awg-quick@awg0.service
ConditionPathExists=!/etc/vpnkit/peerfollow.off
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/vpnkit-peerfollow
TimeoutStartSec=100s
EOF
  cat <<'EOF' | put /etc/systemd/system/vpnkit-peerfollow.timer 644
[Unit]
Description=Verify the cascade peer's DNS address every two minutes
[Timer]
OnBootSec=2min
OnUnitInactiveSec=2min
[Install]
WantedBy=timers.target
EOF
  systemctl daemon-reload
  systemctl is-enabled -q vpnkit-peerfollow.timer || echo vpnkit-peerfollow.timer >> "$VK_RUN/created.list"
  systemctl enable -q --now vpnkit-peerfollow.timer
fi
# удобное имя: relocate-msk, relocate-ams и т. п. (по имени узла из inventory)
safe=$(tr -c 'A-Za-z0-9._-' '_' <<<"$VK_NODE")
if [ "$safe" != relocate ]; then
  [ -e "/usr/local/sbin/relocate-$safe" ] || echo "/usr/local/sbin/relocate-$safe" >> "$VK_RUN/created.list"
  ln -sf /usr/local/sbin/relocate "/usr/local/sbin/relocate-$safe"
fi
say "переезд на новый IP: команда relocate-$safe (или relocate)"
