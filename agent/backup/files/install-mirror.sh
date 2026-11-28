# Both peers pull independently. A missing peer never prevents the local backup.
if [ -n "${VK_MIRROR_PEER:-}" ]; then
  python3 - <<'PY' | put /etc/vpnkit/backup-mirror.json 600
import json, os
def value(name):
    return os.environ["VK_" + name]
keep = int(value("KEEP")) if "VK_KEEP" in os.environ else 7
if keep < 1:
    raise ValueError("backup.keep must be positive")
print(json.dumps(dict(local_ip=value("MIRROR_LOCAL_IP"), peer_ip=value("MIRROR_PEER_IP"),
                      peer=value("MIRROR_PEER"), node=value("NODE"), key=value("MIRROR_KEY"), keep=keep)))
PY
  put /usr/local/lib/vpnkit/backup-mirror 755 < "$VK_RUN/src/backup-mirror.py"
  cat <<EOF | put /etc/systemd/system/vpnkit-backup-peer.socket 644
[Unit]
Description=Encrypted backup exchange on awg0
DefaultDependencies=no
After=network.target awg-quick@awg0.service
Wants=awg-quick@awg0.service
PartOf=awg-quick@awg0.service
Before=shutdown.target
Conflicts=shutdown.target
[Socket]
ListenStream=$VK_MIRROR_LOCAL_IP:19459
BindToDevice=awg0
FreeBind=yes
Accept=yes
MaxConnections=4
[Install]
WantedBy=multi-user.target awg-quick@awg0.service
EOF
  cat <<'EOF' | put /etc/systemd/system/vpnkit-backup-peer@.service 644
[Unit]
Description=Read encrypted backup for peer
[Service]
ExecStart=/usr/local/lib/vpnkit/backup-mirror serve
StandardInput=socket
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
EOF
  cat <<'EOF' | put /etc/systemd/system/vpnkit-backup-pull.service 644
[Unit]
Description=Verify and save encrypted backup from peer
After=awg-quick@awg0.service
[Service]
Type=oneshot
ExecStart=/usr/local/lib/vpnkit/backup-mirror pull
UMask=0077
NoNewPrivileges=yes
EOF
  cat <<'EOF' | put /etc/systemd/system/vpnkit-backup-pull.timer 644
[Unit]
Description=Refresh peer backup
[Timer]
OnBootSec=3min
OnUnitInactiveSec=15min
[Install]
WantedBy=timers.target
EOF
  systemctl daemon-reload
  for unit in vpnkit-backup-peer.socket vpnkit-backup-pull.timer; do
    systemctl is-enabled -q "$unit" || echo "$unit" >> "$VK_RUN/created.list"
    if changed "/etc/systemd/system/$unit"; then
      systemctl reenable -q "$unit"
    else
      systemctl enable -q "$unit"
    fi
    if changed "/etc/systemd/system/$unit" || ! systemctl is-active -q "$unit"; then
      systemctl restart "$unit"
    fi
  done
fi
