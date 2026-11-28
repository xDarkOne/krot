: "${VK_SIDE:?}" "${VK_GEMINI_SOCKS_PORT:?}" "${VK_GEMINI_BIND_IP:?}" "${VK_GEMINI_ENTRY_IP:?}"
base=/usr/local/lib/vpnkit/gemini
for file in gemini-domains.py gemini-config.py; do
  put "$base/$file" 755 < "$VK_RUN/src/$file"
done
printf 'SIDE=%s\nBIND_IP=%s\nSOCKS_PORT=%s\nLISTEN=%s\nPORT=%s\n' "$VK_SIDE" "$VK_GEMINI_BIND_IP" \
  "$VK_GEMINI_SOCKS_PORT" "${VK_GEMINI_LISTEN:-}" "${VK_GEMINI_PORT:-}" | put /etc/vpnkit/gemini-settings.env 600
if [ "$VK_SIDE" = server ]; then
  if [ -s "$VK_RUN/src/gemini-xray.zip" ]; then
    python3 -c 'import shutil,sys,zipfile; shutil.copyfileobj(zipfile.ZipFile(sys.argv[1]).open("xray"), sys.stdout.buffer)' \
      "$VK_RUN/src/gemini-xray.zip" | put "$base/xray" 755
  fi
  [ -x "$base/xray" ] || die "нет проверенного Xray для Gemini"
  snapshot /etc/vpnkit/gemini.json
  cat <<EOF | put /etc/nftables.d/49-vpnkit-gemini.nft 644
table ip vpnkit_gemini {}
flush table ip vpnkit_gemini
table ip vpnkit_gemini {
    chain input {
        type filter hook input priority filter - 5; policy accept;
        ip daddr $VK_GEMINI_BIND_IP tcp dport $VK_GEMINI_SOCKS_PORT iifname != "awg0" drop
        ip daddr $VK_GEMINI_BIND_IP tcp dport $VK_GEMINI_SOCKS_PORT ip saddr != $VK_GEMINI_ENTRY_IP drop
    }
}
EOF
  cat <<'EOF' | put /etc/systemd/system/vpnkit-gemini.service 644
[Unit]
Description=Gemini SOCKS on the cascade exit
Requires=awg-quick@awg0.service
After=awg-quick@awg0.service nftables.service
PartOf=awg-quick@awg0.service
[Service]
DynamicUser=yes
NoNewPrivileges=yes
LoadCredential=config:/etc/vpnkit/gemini.json
ExecStart=/usr/local/lib/vpnkit/gemini/xray run -format json -config %d/config
Restart=on-failure
[Install]
WantedBy=multi-user.target awg-quick@awg0.service
EOF
  runtime_unit=vpnkit-gemini.service
else
  : "${VK_GEMINI_LISTEN:?}" "${VK_GEMINI_PORT:?}"
  snapshot /etc/dnsmasq.d/40-vpnkit-gemini.conf /etc/vpnkit/gemini-route.env /usr/local/etc/xray/config.json
  cat <<EOF | put /etc/nftables.d/49-vpnkit-gemini.nft 644
table ip vpnkit_gemini {}
flush table ip vpnkit_gemini
table ip vpnkit_gemini {
    chain prerouting {
        type nat hook prerouting priority dstnat; policy accept;
        ip daddr $VK_GEMINI_LISTEN tcp dport 443 dnat to $VK_GEMINI_LISTEN:$VK_GEMINI_PORT
    }
}
table inet vpnkit_fw {
    chain input {
        ip daddr $VK_GEMINI_LISTEN udp dport 443 reject
        ip daddr $VK_GEMINI_LISTEN tcp dport $VK_GEMINI_PORT ct status dnat accept
    }
}
EOF
  ip_tool=$(command -v ip)
  cat <<EOF | put /etc/systemd/system/vpnkit-gemini-lo.service 644
[Unit]
Description=Gemini fake DNS address
Before=xray.service
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=$ip_tool address replace $VK_GEMINI_LISTEN/32 dev lo
ExecStop=-$ip_tool address del $VK_GEMINI_LISTEN/32 dev lo
[Install]
WantedBy=multi-user.target
EOF
  printf '[Unit]\nRequires=vpnkit-gemini-lo.service\nAfter=vpnkit-gemini-lo.service\n' \
    | put /etc/systemd/system/xray.service.d/20-vpnkit-gemini.conf 644
  runtime_unit=vpnkit-gemini-lo.service
fi
cat <<'EOF' | put /etc/systemd/system/vpnkit-gemini-rules.service 644
[Unit]
Description=Refresh Gemini domain list
Wants=network-online.target
After=network-online.target
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /usr/local/lib/vpnkit/gemini/gemini-config.py
TimeoutStartSec=4min
EOF
cat <<'EOF' | put /etc/systemd/system/vpnkit-gemini-rules.timer 644
[Unit]
Description=Refresh Gemini domains daily
[Timer]
OnCalendar=daily
RandomizedDelaySec=20min
Persistent=true
[Install]
WantedBy=timers.target
EOF
python3 "$base/gemini-config.py" --initialize
nft -c -f /etc/nftables.conf
systemctl reload nftables
systemctl daemon-reload
for unit in "$runtime_unit" vpnkit-gemini-rules.timer; do
  systemctl is-enabled -q "$unit" || echo "$unit" >> "$VK_RUN/created.list"
  systemctl enable -q "$unit"
  if changed "/etc/systemd/system/$unit" || ! systemctl is-active -q "$unit"; then
    systemctl restart "$unit"
  fi
done
if [ "$VK_SIDE" = client ]; then
  systemctl restart dnsmasq
  /usr/local/sbin/vpnkit-gen.py build
else
  systemctl restart vpnkit-gemini
fi
