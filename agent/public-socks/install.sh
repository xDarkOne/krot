: "${VK_PORT:?}" "${VK_EXIT_PORT:?}" "${VK_ENTRY_TUN:?}" "${VK_EXIT_TUN:?}"
wan=$(ip -4 route show default | awk '{for(i=1;i<NF;i++) if($i=="dev"){print $(i+1);exit}}')
[[ "$wan" =~ ^[a-zA-Z0-9._-]+$ ]] || die "не найден внешний интерфейс"
test -z "$(ss -Hlt "sport = :$VK_PORT")" || die "TCP/$VK_PORT уже занят"

cat <<EOF | put /etc/nftables.d/28-vpnkit-public-socks.nft 644
table ip vpnkit_public_socks {
}
flush table ip vpnkit_public_socks
table ip vpnkit_public_socks {
    chain prerouting {
        type nat hook prerouting priority dstnat; policy accept;
        iifname "$wan" fib daddr type local tcp dport $VK_PORT dnat to $VK_EXIT_TUN:$VK_EXIT_PORT
    }
    chain postrouting {
        type nat hook postrouting priority srcnat; policy accept;
        oifname "awg0" ip daddr $VK_EXIT_TUN tcp dport $VK_EXIT_PORT ct status dnat ct original proto-dst $VK_PORT snat to $VK_ENTRY_TUN
    }
}
table inet vpnkit_fw {
    chain forward {
        iifname "$wan" oifname "awg0" ip daddr $VK_EXIT_TUN tcp dport $VK_EXIT_PORT ct status dnat ct original proto-dst $VK_PORT accept
    }
}
EOF
nft -c -f /etc/nftables.conf
systemctl reload nftables
