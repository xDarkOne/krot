apt_install python3 unattended-upgrades
put /usr/local/sbin/autoupdate 755 < "$VK_RUN/src/autoupdate.py"
python3 - <<'PY' | put /etc/vpnkit/autoupdate.json 600
import json, os
print(json.dumps({"role": os.environ["VK_ROLE"], "peer_ip": os.environ["VK_PEER_TUN"],
                  "kernel_trial": os.getenv("VK_KERNEL_TRIAL") == "true"}))
PY
cat <<'EOF' | put /etc/systemd/system/autoupdate.service 644
[Unit]
Description=Krot cascade maintenance and component updates
Wants=network-online.target
After=network-online.target
[Service]
Type=oneshot
StateDirectory=autoupdate
StateDirectoryMode=0700
UMask=0077
ExecStart=/usr/local/sbin/autoupdate run
TimeoutStartSec=55min
EOF
cat <<'EOF' | put /etc/systemd/system/autoupdate.timer 644
[Unit]
Description=Daily cascade maintenance
[Timer]
OnCalendar=*-*-* 04:30:00
RandomizedDelaySec=10min
Persistent=false
[Install]
WantedBy=timers.target
EOF
cat <<'EOF' | put /etc/systemd/system/kernel-bootcheck.service 644
[Unit]
Description=Verify a Krot trial kernel
ConditionPathExists=/var/lib/autoupdate/trial.json
Wants=network-online.target
After=network-online.target awg-quick@awg0.service
[Service]
Type=oneshot
TimeoutStartSec=4min
ExecStart=/usr/local/sbin/autoupdate check-kernel
[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
for unit in autoupdate.timer kernel-bootcheck.service; do
  systemctl is-enabled -q "$unit" || echo "$unit" >> "$VK_RUN/created.list"
  systemctl enable -q "$unit"
done
if changed /etc/systemd/system/autoupdate.timer; then
  systemctl restart autoupdate.timer
else
  systemctl start autoupdate.timer
fi
