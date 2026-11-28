# backup: откат прогона. Уже сделанные копии в /var/backups/vpnkit не удаляются.
grep -qxF vpnkit-backup.timer "$VK_RUN/created.list" 2>/dev/null && systemctl disable -q --now vpnkit-backup.timer 2>/dev/null || true
for unit in vpnkit-backup-peer.socket vpnkit-backup-pull.timer; do
  if grep -qxF "$unit" "$VK_RUN/created.list" 2>/dev/null; then systemctl disable -q --now "$unit"; fi
done
restore_snapshot
systemctl daemon-reload
if systemctl is-active -q vpnkit-backup-peer.socket; then systemctl restart vpnkit-backup-peer.socket; fi
say "откат backup выполнен"
