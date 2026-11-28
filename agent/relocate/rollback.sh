# relocate: откат прогона.
if grep -qxF vpnkit-peerfollow.timer "$VK_RUN/created.list" 2>/dev/null; then
  systemctl disable -q --now vpnkit-peerfollow.timer 2>/dev/null || true
fi
restore_snapshot
systemctl daemon-reload
for l in /usr/local/sbin/relocate-*; do
  [ -L "$l" ] && grep -qxF "$l" "$VK_RUN/created.list" 2>/dev/null && rm -f "$l"
done
say "откат relocate выполнен"
