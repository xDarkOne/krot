# relocate: удаление команд переезда.
if [ -e /etc/systemd/system/vpnkit-peerfollow.timer ]; then
  systemctl disable -q --now vpnkit-peerfollow.timer
  rm -f /etc/systemd/system/vpnkit-peerfollow.{service,timer}
  systemctl daemon-reload
fi
rm -f /usr/local/sbin/vpnkit-peerfollow /etc/vpnkit/peerfollow.json
rm -f /usr/local/sbin/relocate /usr/local/sbin/relocate-* /usr/local/sbin/vpnkit-reip /usr/local/sbin/vpnkit-dns /etc/vpnkit/relocate.conf
say "relocate удалён"
