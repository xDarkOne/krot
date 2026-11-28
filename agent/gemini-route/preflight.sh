: "${VK_SIDE:?}"
if [ "$VK_SIDE" = client ]; then
  [ -s /etc/vpnkit/xray.env ] || die "нет конфигурации Xray на входе"
fi
systemctl is-active -q awg-quick@awg0 || die "первым установите awg0"
