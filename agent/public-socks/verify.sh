nft list table ip vpnkit_public_socks >/dev/null
timeout 5 bash -c 'exec 7<>"/dev/tcp/$1/$2"' _ "$VK_EXIT_TUN" "$VK_EXIT_PORT" || die "Dante недоступен через awg0"
say "публичный SOCKS5 TCP/$VK_PORT направлен на Dante через awg0"
