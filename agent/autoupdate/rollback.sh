for unit in autoupdate.timer kernel-bootcheck.service; do
  if grep -qxF "$unit" "$VK_RUN/created.list" 2>/dev/null; then
    systemctl disable -q --now "$unit" 2>/dev/null || true
  fi
done
restore_snapshot
systemctl daemon-reload
if systemctl is-active -q autoupdate.timer; then systemctl restart autoupdate.timer; fi
