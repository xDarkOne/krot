package inventory

import (
	"fmt"
	"strings"
)

// PortableOptionalModules are the additional modules selected by the portable cascade preset.
var PortableOptionalModules = []string{
	"client-awg-legacy", "aivpn", "csqtt",
	"exit-socks", "public-socks", "gemini-route", "autoupdate", "vpn-bot", "vpn-panel",
}

// ApplyPortableCascade adds fresh-install defaults. An explicitly configured choice wins.
func (inv *Inventory) ApplyPortableCascade() {
	useExitSocks := true
	for _, n := range inv.Nodes {
		if n.Role == "exit" && fmt.Sprint(n.Modules["exit-socks"]["enabled"]) == "false" {
			useExitSocks = false
		}
	}
	for _, n := range inv.Nodes {
		n.defaults("autoupdate", map[string]any{"enabled": true, "kernel_trial": true})
		n.defaults("gemini-route", map[string]any{"enabled": true})
		switch n.Role {
		case "entry":
			n.defaults("client-awg", map[string]any{"port": 51822})
			n.defaults("client-awg-legacy", map[string]any{"enabled": true, "port": 51820})
			n.defaults("hysteria2", map[string]any{"per_client": true})
			if useExitSocks {
				n.defaults("public-socks", map[string]any{"enabled": true})
				n.defaults("xray", map[string]any{"socks_exit_domains": []any{
					"gemini.google.com", "aistudio.google.com", "generativelanguage.googleapis.com",
					"notebooklm.google.com", "gemini.gstatic.com",
				}})
			}
			for _, m := range []string{"aivpn", "csqtt", "vpn-bot", "vpn-panel"} {
				n.defaults(m, map[string]any{"enabled": true})
			}
		case "exit":
			if hasExitName(n) {
				reserve := n.Modules["cascade-awg0"]
				if _, set := reserve["reserve_transport"]; !set {
					reality, _ := reserve["reality_server_name"].(string)
					if strings.TrimSpace(reality) == "" {
						n.defaults("cascade-awg0", map[string]any{"reserve_transport": "xhttp"})
					}
				}
			}
			n.defaults("exit-socks", map[string]any{"enabled": true})
		}
	}
}

func (n *Node) defaults(module string, values map[string]any) {
	if n.Modules == nil {
		n.Modules = map[string]map[string]any{}
	}
	if n.Modules[module] == nil {
		n.Modules[module] = map[string]any{}
	}
	for key, value := range values {
		if _, exists := n.Modules[module][key]; !exists {
			n.Modules[module][key] = value
		}
	}
}

func hasExitName(n *Node) bool {
	switch names := n.Modules["nginx-tls"]["names"].(type) {
	case []any:
		for _, name := range names {
			if value, ok := name.(string); ok && strings.TrimSpace(value) != "" {
				return true
			}
		}
	case []string:
		for _, name := range names {
			if strings.TrimSpace(name) != "" {
				return true
			}
		}
	}
	return false
}
