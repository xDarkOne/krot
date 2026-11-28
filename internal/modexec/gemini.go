package modexec

import (
	"fmt"
	"net/netip"

	"github.com/xDarkOne/krot/internal/inventory"
)

func prepareGeminiRoute(inv *inventory.Inventory, n *inventory.Node, p map[string]string) (map[string]string, error) {
	entry, exit, err := pair(inv)
	if err != nil {
		return nil, err
	}
	if fmt.Sprint(entry.Modules["gemini-route"]["enabled"]) != "true" || fmt.Sprint(exit.Modules["gemini-route"]["enabled"]) != "true" {
		return nil, fmt.Errorf("gemini-route: включите модуль на обоих узлах каскада")
	}
	addrExit, addrEntry, _, _, err := cascadeAddresses(exit)
	if err != nil {
		return nil, err
	}
	params := Params(exit, "gemini-route")
	if err := transportPort(params, "SOCKS_PORT", "10866"); err != nil {
		return nil, err
	}
	if Params(exit, "exit-socks")["PORT"] == params["SOCKS_PORT"] || params["SOCKS_PORT"] == "1080" {
		return nil, fmt.Errorf("gemini-route: порт SOCKS Gemini совпадает с Dante")
	}
	p["GEMINI_SOCKS_PORT"], p["GEMINI_BIND_IP"], p["GEMINI_ENTRY_IP"] = params["SOCKS_PORT"], addrExit, addrEntry
	p["SIDE"] = "server"
	if n == exit {
		p["XRAY_VERSION"], p["XRAY_SHA256_AMD64"], p["XRAY_SHA256_ARM64"] = XrayVersion, xraySHA256AMD64, xraySHA256ARM64
		return p, nil
	}
	p["SIDE"] = "client"
	address := p["FAKE_DNS_IP"]
	if address == "" {
		address = "10.9.255.1"
	}
	ip, err := netip.ParseAddr(address)
	if err != nil || !ip.Is4() || !ip.IsPrivate() || address == addrExit || address == addrEntry {
		return nil, fmt.Errorf("gemini-route: fake_dns_ip должен быть отдельным приватным IPv4-адресом")
	}
	if err := transportPort(p, "FAKE_DNS_PORT", "10867"); err != nil {
		return nil, err
	}
	if p["FAKE_DNS_PORT"] == "443" || p["FAKE_DNS_PORT"] == "80" || p["FAKE_DNS_PORT"] == p["SSH_PORT"] {
		return nil, fmt.Errorf("gemini-route: fake_dns_port используется nginx или SSH")
	}
	p["GEMINI_LISTEN"], p["GEMINI_PORT"] = ip.String(), p["FAKE_DNS_PORT"]
	return p, nil
}
