for unit in vpnkit-gemini.service vpnkit-gemini-lo.service vpnkit-gemini-rules.timer; do
  if grep -qxF "$unit" "$VK_RUN/created.list" 2>/dev/null; then
    systemctl disable -q --now "$unit" 2>/dev/null || true
  fi
done
restore_snapshot
systemctl daemon-reload
[ -e /etc/nftables.d/49-vpnkit-gemini.nft ] || nft delete table ip vpnkit_gemini 2>/dev/null || true
systemctl reload nftables
for unit in dnsmasq xray vpnkit-gemini; do
  if systemctl is-active -q "$unit"; then systemctl restart "$unit"; fi
done
