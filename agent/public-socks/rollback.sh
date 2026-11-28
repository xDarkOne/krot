restore_snapshot
[ -e /etc/nftables.d/28-vpnkit-public-socks.nft ] || nft delete table ip vpnkit_public_socks 2>/dev/null || true
systemctl reload nftables
