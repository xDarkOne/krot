systemctl is-active -q vpnkit-gemini-rules.timer || die "не запущен таймер правил Gemini"
if [ "$VK_SIDE" = server ]; then
  systemctl is-active -q vpnkit-gemini || die "не запущен Xray Gemini"
  socket=$(ss -Hlt "sport = :$VK_GEMINI_SOCKS_PORT")
  grep -Fq "$VK_GEMINI_BIND_IP:$VK_GEMINI_SOCKS_PORT" <<<"$socket" || die "нет сокета Gemini на awg0"
else
  systemctl is-active -q vpnkit-gemini-lo.service || die "нет адреса fake DNS"
  /usr/local/bin/xray run -test -config /usr/local/etc/xray/config.json >/dev/null
fi
